"""Run a fixed Harvey dev spec on the team's Recurva layers using provider quota."""

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from examples.harvey.author_trajectory import (
    COMPACT_FORMAT,
    EDITOR_REQUEST_BYTES,
    FORMAT,
    HISTORY_BYTES,
    ROLLOUT_BYTES,
    TOOL_BYTES,
    AuthorTrajectory,
)
from examples.harvey.lab_executor import LabExecutor
from examples.harvey.online.planner import StreamConfig, digest
from examples.harvey.run_pilot import source_hashes
from examples.harvey.team_experiment import HarveyExperiment, actor_tasks

from .key_provider import KeyQuotaProvider


async def run(
    project,
    spec_path,
    run_path,
    resume=False,
    author_context=False,
    context_profile=None,
    split=None,
):
    profile = context_profile or ("author" if author_context else "compact")
    if profile not in {"legacy", "author", "compact"}:
        raise ValueError("Unknown editor context profile")
    project = project.resolve()
    package = project / "downstreams/tasks/src"
    spec = json.loads(spec_path.read_text())
    cfg = spec["backend"]
    stream = StreamConfig(**{**spec["stream"], "task_ids": tuple(spec["stream"]["task_ids"])})
    resolved_split = split or spec.get("split", "dev")
    tasks = actor_tasks(
        stream,
        project / ".runtime/harvey-harness2-data-20261112-001",
        project / "downstreams/tasks/docs/harvey-harness2/split.lock.json",
        resolved_split,
    )
    creds = cfg["credentials"]
    base = os.environ[creds["base_url_env"]].rstrip("/")
    endpoint = urlsplit(base)
    if (
        endpoint.scheme != "https"
        or not endpoint.hostname
        or endpoint.username
        or endpoint.password
        or endpoint.query
        or endpoint.fragment
    ):
        raise ValueError("Expected HTTPS Harvey model gateway")
    limits = cfg["limits"]

    def _keys_for(role):
        role_env = os.environ.get(f"RSI_LAB_{role.upper()}_API_KEY", "").strip()
        if role_env:
            return tuple(k.strip() for k in role_env.split(",") if k.strip())
        pool_env = os.environ.get("RSI_LAB_API_KEY_POOL", "").strip()
        if pool_env:
            return tuple(k.strip() for k in pool_env.split(",") if k.strip())
        return (os.environ[creds["api_key_env"]],)

    models = {
        role: KeyQuotaProvider(
            byte_limit=(
                min(EDITOR_REQUEST_BYTES, limits["max_request_bytes"])
                if profile == "compact" and role == "improver"
                else limits["max_request_bytes"]
            ),
            model=cfg[f"{role}_model"],
            name=role,
            base_url=base,
            api_key=_keys_for(role)[0],
            api_keys=_keys_for(role),
            start_index=idx,
            cooldown_s=15.0,
            concurrent_cooldown_s=3.0,
            max_attempts=16,
            max_backoff_s=20.0,
            stream=True,
            first_byte_timeout_s=limits["request_timeout_seconds"],
        )
        for idx, role in enumerate(("solver", "improver"))
    }
    source = digest(source_hashes(package))
    identity = {
        "substrate": "lab-podman",
        "spec_digest": digest(spec),
        "source": source,
        "endpoint": digest(base),
        "accounting_policy": "provider-quota",
        "operator_sources": {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (Path(__file__), Path(__file__).with_name("key_provider.py"))
        },
    }
    renderer = None
    if profile != "legacy":
        renderer = AuthorTrajectory(
            spec["author_root"], spec["author_inventory"], compact=profile == "compact"
        )
        identity["trajectory_format"] = COMPACT_FORMAT if renderer.compact else FORMAT
        if renderer.compact:
            identity["editor_context_limits_bytes"] = {
                "tool": TOOL_BYTES,
                "rollout": ROLLOUT_BYTES,
                "history": HISTORY_BYTES,
                "request": models["improver"].byte_limit,
            }
    executor = LabExecutor(run_path / "attempts", cfg, package, renderer=renderer)
    if resume and (run_path / "declaration.json").is_file():
        prior_decl = json.loads((run_path / "declaration.json").read_text())
        prior_exec = prior_decl.get("execution", {})
        resumable_keys = ("operator_sources", "source")
        changed = {k: identity[k] for k in resumable_keys if prior_exec.get(k) != identity.get(k)}
        if changed and {k: v for k, v in prior_exec.items() if k not in resumable_keys} == {
            k: v for k, v in identity.items() if k not in resumable_keys
        }:
            with (run_path / "transport-resumes.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(changed, sort_keys=True) + "\n")
            for k in changed:
                identity[k] = prior_exec[k]
    experiment = HarveyExperiment(
        run_path,
        stream,
        spec["h0"],
        tasks,
        executor,
        execution_identity=identity,
    )
    seal = await experiment.run(models=models, resume=resume)
    print(
        json.dumps(
            {
                "tasks": len(seal["tasks"]),
                "adopted": len(seal["adopted"]),
                "failed_tasks": seal["failed_tasks"],
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("project", "spec", "run"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--split", choices=("dev", "test"), default=None)
    profiles = parser.add_mutually_exclusive_group()
    profiles.add_argument(
        "--author-context", action="store_true", help="Use author-size trajectories"
    )
    profiles.add_argument(
        "--context-profile",
        choices=("compact", "author", "legacy"),
        help="New runs default to compact",
    )
    args = parser.parse_args()
    asyncio.run(
        run(
            args.project,
            args.spec,
            args.run,
            args.resume,
            args.author_context,
            args.context_profile,
            args.split,
        )
    )
