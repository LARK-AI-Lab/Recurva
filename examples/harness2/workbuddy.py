"""WorkBuddy-Bench (Office) backend: task loading, docker sandbox, grading.

The grading path reproduces upstream ``CompositeVerifier`` for the Office
subset without Harbor:

1. ``prepare_command`` + ``_rule_command`` (extracted verbatim from upstream
   ``shared/verifier/rule.py``) run as root inside the task container after
   the agent finished, with ``tests/`` uploaded only at that point.
2. The rubric LLM judge runs on the host over the copied ``/logs/verifier``
   using upstream prompt rendering / parsing helpers from
   ``shared/verifier/llm.py``.
3. ``score_merge`` from ``judge.yaml`` combines rule and LLM scores.

Upstream helper functions are extracted with ``ast`` so that this module does
not need the ``workbuddy_bench`` package or its virtualenv.
"""

from __future__ import annotations

import ast
import concurrent.futures
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
import tomllib
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any, NotRequired, TypedDict

from .llm import ChatClient, LLMError, Usage

WB_ROOT = Path(os.environ.get("H2_WORKBUDDY_ROOT", "workbuddy-bench")).resolve()
OFFICE = WB_ROOT / "datasets" / "wb-bench-office-v1.0"
VERIFIER_SRC = OFFICE / "shared" / "verifier"
IMAGE_PREFIX = "recurva-wbo/"
# Containers are labelled with their owning process, so one experiment's cleanup
# never removes another concurrently running experiment's containers.
OWNER = os.environ.get("H2_OWNER") or str(os.getpid())


# --------------------------------------------------------------------------
# Upstream helper extraction


def _extract(
    path: Path, names: Iterable[str], extra: dict[str, Any] | None = None
) -> dict[str, Any]:
    wanted = set(names)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    body: list[ast.stmt] = []
    for node in tree.body:
        name = None
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            name = node.name
        elif (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            name = node.targets[0].id
        if name in wanted:
            body.append(node)
    module = ast.Module(body=body, type_ignores=[])
    ns: dict[str, Any] = {
        "json": json,
        "re": re,
        "Path": Path,
        "Any": Any,
        "NotRequired": NotRequired,
        "TypedDict": TypedDict,
        **(extra or {}),
    }
    exec(compile(module, str(path), "exec"), ns)  # noqa: S102 - trusted upstream source
    missing = wanted - ns.keys()
    if missing:
        raise RuntimeError(f"upstream helpers missing from {path}: {sorted(missing)}")
    return ns


@cache
def _verifier_helpers() -> tuple[dict[str, Any], dict[str, Any]]:
    """Only a real grading run needs the external WorkBuddy checkout."""
    if not VERIFIER_SRC.is_dir():
        raise FileNotFoundError(
            f"Missing {VERIFIER_SRC}. Set H2_WORKBUDDY_ROOT to the WorkBuddy-Bench checkout."
        )
    rules = _extract(VERIFIER_SRC / "rule.py", ["prepare_command", "_rule_command"])
    llm = _extract(
        VERIFIER_SRC / "llm.py",
        [
            "_MAX_RAW_RESPONSE_CHARS",
            "_TEXT_LIKE_TYPES",
            "_RUBRIC_PROMPT",
            "_RubricResult",
            "_load_json",
            "_load_rule_reward",
            "_load_artifact_manifest",
            "_artifact_records",
            "_load_artifact_evidence",
            "_load_declared_verifier_text",
            "_missing_artifact_result",
            "_render_prompt",
            "_format_criteria",
            "_as_str_list",
            "_parse_json_response",
            "_parse_or_recover_json_response",
            "_find_json_object_spans",
            "_strip_json_string_literals",
            "_parse_rubric_response",
            "_normalize_rubric_response",
            "_build_repair_prompt",
            "_rubric_fail",
        ],
    )
    return rules, llm


# --------------------------------------------------------------------------
# Tasks


@dataclass(frozen=True)
class Task:
    task_id: str
    path: Path
    instruction: str
    category: str
    difficulty: str
    agent_timeout_s: float
    cpus: int
    memory_mb: int

    @property
    def image(self) -> str:
        return IMAGE_PREFIX + self.task_id.lower()


def load_task(task_id: str) -> Task:
    path = OFFICE / "tasks" / task_id
    meta = tomllib.loads((path / "task.toml").read_text(encoding="utf-8"))
    env = meta.get("environment", {})
    return Task(
        task_id=task_id,
        path=path,
        instruction=(path / "instruction.md").read_text(encoding="utf-8"),
        category=str(meta.get("metadata", {}).get("category", "")),
        difficulty=str(meta.get("metadata", {}).get("difficulty", "")),
        agent_timeout_s=float(meta.get("agent", {}).get("timeout_sec", 1800.0)),
        cpus=int(env.get("cpus", 2)),
        memory_mb=int(env.get("memory_mb", 4096)),
    )


def list_tasks(category: str | None = None) -> list[str]:
    ids = sorted(p.name for p in (OFFICE / "tasks").iterdir() if (p / "task.toml").is_file())
    if category is None:
        return ids
    return [t for t in ids if load_task(t).category == category]


def ensure_image(task: Task, *, timeout_s: float = 900.0) -> None:
    probe = subprocess.run(["docker", "image", "inspect", task.image], capture_output=True)
    if probe.returncode == 0:
        return
    subprocess.run(
        ["docker", "build", "-q", "-t", task.image, str(task.path / "environment")],
        check=True,
        capture_output=True,
        timeout=timeout_s,
    )


# --------------------------------------------------------------------------
# Sandbox


@dataclass(frozen=True)
class ExecResult:
    exit_code: int
    output: str
    timed_out: bool
    duration_s: float


def _missing_path(stderr: str) -> bool:
    """``docker cp`` reports a missing source path this way."""
    return "Could not find the file" in stderr or "No such container:path" in stderr


class Sandbox:
    """One task container driven through ``docker exec`` (bridge network)."""

    def __init__(self, task: Task, *, name: str | None = None) -> None:
        self.task = task
        self.name = name or f"recurva-wb-{uuid.uuid4().hex[:12]}"
        self.started = False

    def __enter__(self) -> Sandbox:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def start(self) -> None:
        ensure_image(self.task)
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                self.name,
                "--network",
                "bridge",
                "--add-host",
                "host.docker.internal:host-gateway",
                f"--cpus={self.task.cpus}",
                f"--memory={self.task.memory_mb}m",
                "--label",
                "recurva.harness2=1",
                "--label",
                f"recurva.harness2.owner={OWNER}",
                self.task.image,
                "sleep",
                "infinity",
            ],
            check=True,
            capture_output=True,
            timeout=120,
        )
        self.started = True
        self.exec(
            "id -u dev >/dev/null 2>&1 || useradd -m -s /bin/bash dev; "
            "chown -R dev:dev /workspace; mkdir -p /opt/harness /logs/verifier; "
            "git config --system --add safe.directory /workspace",
            user="root",
            timeout_s=120,
        )

    def close(self) -> None:
        if self.started:
            subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, timeout=120)
            self.started = False

    def exec(
        self,
        command: str,
        *,
        user: str = "dev",
        cwd: str = "/workspace",
        timeout_s: float = 300.0,
        env: dict[str, str] | None = None,
        max_output: int = 200_000,
    ) -> ExecResult:
        args = ["docker", "exec", "-u", user, "-w", cwd]
        for key, value in (env or {}).items():
            args += ["-e", f"{key}={value}"]
        # ``timeout`` inside the container kills the process tree on expiry.
        args += [
            self.name,
            "timeout",
            "-k",
            "5",
            str(int(max(1, timeout_s))),
            "bash",
            "-lc",
            command,
        ]
        started = time.monotonic()
        try:
            proc = subprocess.run(args, capture_output=True, timeout=timeout_s + 30)
            out = proc.stdout + proc.stderr
            code = proc.returncode
        except subprocess.TimeoutExpired as exc:
            out = (exc.stdout or b"") + (exc.stderr or b"")
            code = 124
        text = out.decode("utf-8", "replace")
        if len(text) > max_output:
            text = text[: max_output // 2] + "\n...[truncated]...\n" + text[-max_output // 2 :]
        return ExecResult(code, text, code == 124, time.monotonic() - started)

    def put_tree(self, files: dict[str, bytes], dest: str, *, owner: str = "dev") -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for rel, data in files.items():
                p = Path(tmp) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            subprocess.run(
                ["docker", "exec", "-u", "root", self.name, "mkdir", "-p", dest],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["docker", "cp", f"{tmp}/.", f"{self.name}:{dest}"],
                check=True,
                capture_output=True,
                timeout=300,
            )
        self.exec(f"chown -R {owner}:{owner} {dest}", user="root", timeout_s=60)

    def put_dir(self, src: Path, dest: str) -> None:
        subprocess.run(
            ["docker", "exec", "-u", "root", self.name, "mkdir", "-p", dest],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["docker", "cp", f"{src}/.", f"{self.name}:{dest}"],
            check=True,
            capture_output=True,
            timeout=300,
        )

    def get_dir(self, src: str, dest: Path) -> None:
        """Copy ``src`` out of the container; a missing ``src`` leaves ``dest`` empty.

        (An agent may delete or never create its output directory: that is a result
        to grade, not an infrastructure failure.)
        """
        dest.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(
            ["docker", "cp", f"{self.name}:{src}/.", str(dest)],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if r.returncode != 0 and not _missing_path(r.stderr):
            raise subprocess.CalledProcessError(r.returncode, r.args, r.stdout, r.stderr)


# --------------------------------------------------------------------------
# Grading


@dataclass
class Grade:
    reward: float | None
    rule_score: float | None
    llm_score: float | None
    status: str
    rubrics: list[dict[str, Any]] = field(default_factory=list)
    judge_usage: Usage = field(default_factory=Usage)
    duration_s: float = 0.0
    error: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "reward": self.reward,
            "rule_score": self.rule_score,
            "llm_score": self.llm_score,
            "status": self.status,
            "rubrics": self.rubrics,
            "judge_usage": self.judge_usage.__dict__,
            "duration_s": round(self.duration_s, 2),
            "error": self.error,
        }


def _unit(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if 0.0 <= f <= 1.0 else None


def grade(
    sandbox: Sandbox,
    out_dir: Path,
    judge: ChatClient | None,
    *,
    judge_concurrency: int = 4,
) -> Grade:
    """Grade the sandbox's current /workspace. Uploads tests only now."""
    started = time.monotonic()
    rules, llm = _verifier_helpers()
    task = sandbox.task
    sandbox.put_dir(task.path / "tests", "/tests")
    verifier_toml = tomllib.loads(
        (task.path / "tests" / "verifier.toml").read_text(encoding="utf-8")
    )
    env = {str(k): str(v) for k, v in verifier_toml.get("env", {}).items()}
    cwd = str(verifier_toml.get("run", {}).get("cwd", "/workspace"))
    prep = sandbox.exec(rules["prepare_command"](), user="root", cwd=cwd, timeout_s=300, env=env)
    rule = sandbox.exec(
        rules["_rule_command"](verifier_toml["run"]["command"]),
        user="root",
        cwd=cwd,
        timeout_s=1800,
        env=env,
    )
    judge_cfg = sandbox.exec(
        "python3 -c 'import json,yaml,sys; "
        'json.dump(yaml.safe_load(open("/tests/judge.yaml")), sys.stdout, ensure_ascii=False)\'',
        user="root",
        timeout_s=60,
    )
    vdir = out_dir / "verifier"
    if vdir.exists():
        shutil.rmtree(vdir)
    sandbox.get_dir("/logs/verifier", vdir)
    (vdir / "_prepare.log").write_text(prep.output, encoding="utf-8")
    (vdir / "_rule.log").write_text(rule.output, encoding="utf-8")

    rule_reward = llm["_load_rule_reward"](vdir)
    rule_score = _unit(rule_reward.get("test_pass_rate", rule_reward.get("reward")))
    if rule_reward.get("test_status") == "build_error" or rule_score is None:
        return Grade(
            None,
            rule_score,
            None,
            "build_error",
            duration_s=time.monotonic() - started,
            error=f"rule stage failed (exit {rule.exit_code})",
        )
    try:
        cfg = (
            json.loads(judge_cfg.output.strip().splitlines()[-1])
            if judge_cfg.exit_code == 0
            else None
        )
    except (json.JSONDecodeError, IndexError):
        cfg = None
    if cfg is None and not (task.path / "tests" / "judge.yaml").exists():
        cfg = {}

    def invalid_config() -> Grade:
        return Grade(
            None, rule_score, None, "invalid_judge_config", duration_s=time.monotonic() - started
        )

    if not isinstance(cfg, dict):
        return invalid_config()
    llm_cfg = cfg.get("llm_judge", {})
    merge = cfg.get("score_merge", {})
    if not isinstance(llm_cfg, dict) or not isinstance(merge, dict):
        return invalid_config()
    rubrics = llm_cfg.get("rubrics", [])
    if not isinstance(rubrics, list) or not all(isinstance(r, dict) for r in rubrics):
        return invalid_config()
    rw, lw = 1.0, 0.0
    method = merge.get("method", "rule_only" if not merge and not rubrics else None)
    if method not in ("weighted_sum", "rule_only"):
        return invalid_config()
    if method == "weighted_sum":
        try:
            rw = float(merge.get("rule_weight", 1.0))
            lw = float(merge.get("llm_weight", 0.0))
        except (TypeError, ValueError, OverflowError):
            return invalid_config()
        if min(rw, lw) < 0 or rw + lw == 0 or not math.isfinite(rw + lw):
            return invalid_config()
    declarations = [a for a in cfg.get("artifacts") or [] if isinstance(a, dict)]

    results: list[dict[str, Any]] = []
    usage = Usage()
    llm_score: float | None = None
    if lw > 0 and rubrics and judge is not None:
        records = llm["_artifact_records"](llm["_load_artifact_manifest"](vdir))
        artifacts = llm["_load_artifact_evidence"](
            verifier_dir=vdir, declarations=declarations, records=records
        )

        def one(rubric: dict[str, Any]) -> tuple[dict[str, Any], Usage]:
            preset = llm["_missing_artifact_result"](rubric, artifacts, declarations)
            if preset is not None:
                return dict(preset), Usage()
            prompt = llm["_render_prompt"](
                instruction=task.instruction,
                rule_reward=rule_reward,
                rubric=rubric,
                artifacts=artifacts,
            )
            if len(prompt) > 180_000:
                prompt = prompt[:180_000]
            rid = str(rubric.get("id") or "")
            used = Usage()
            try:
                res = judge.chat([{"role": "user", "content": prompt}], max_tokens=4096)
                used = used + res.usage
                parsed = llm["_parse_rubric_response"](rid, res.content)
                if parsed.get("error_type") == "format_error":
                    res = judge.chat(
                        [{"role": "user", "content": llm["_build_repair_prompt"](rid, prompt)}],
                        max_tokens=1024,
                    )
                    used = used + res.usage
                    parsed = llm["_parse_rubric_response"](rid, res.content)
                    parsed["repair_attempted"] = True
                return dict(parsed), used
            except LLMError as exc:
                return {
                    "id": rid,
                    "verdict": "error",
                    "score": None,
                    "reason": str(exc)[:300],
                }, used

        with concurrent.futures.ThreadPoolExecutor(judge_concurrency) as pool:
            for res, used in pool.map(one, rubrics):
                results.append(res)
                usage = usage + used
        scored = [v for r in results if (v := _unit(r.get("score"))) is not None]
        if scored and len(scored) == len(results):
            llm_score = sum(scored) / len(scored)

    reward: float | None = rule_score
    if lw > 0:
        reward = None if llm_score is None else (rule_score * rw + llm_score * lw) / (rw + lw)
    status = "ok" if reward is not None else "judge_unavailable"
    g = Grade(
        None if reward is None else round(reward, 4),
        rule_score,
        llm_score,
        status,
        results,
        usage,
        time.monotonic() - started,
    )
    (out_dir / "grade.json").write_text(
        json.dumps(g.to_json(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return g


def cleanup_stale_containers(owner: str | None = OWNER) -> None:
    """Remove this owner's task containers (owner=None: every harness2 container)."""
    label = "recurva.harness2=1" if owner is None else f"recurva.harness2.owner={owner}"
    ids = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label={label}"], capture_output=True, text=True
    ).stdout.split()
    if ids:
        subprocess.run(["docker", "rm", "-f", *ids], capture_output=True)


Progress = Callable[[str], None]
