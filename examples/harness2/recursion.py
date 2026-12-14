"""Harness^2 task-level recursion (parallel mode) and domain library.

Faithful in structure to google-research/harness2 ``core/recursion.py`` and
``core/selection.py``:

    base1..k  -> inv1..k, dom1..k (propose, probe once each)
              -> agg1..k (compose from all evidence, probe once each)
              -> blind selection over the k finals (by deliverable only)
              -> reflection: edit verdicts + at most one library entry

Decision makers see trajectories and deliverables only (the X side).  Grades
(the Y side) are returned separately and never written into any context.

The heavy lifting is injected through ``Runtime`` so the same algorithm runs
standalone (P1) and inside Recurva Methods (P2).
"""

from __future__ import annotations

import concurrent.futures
import json
import random
import re
import shutil
import tarfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import harness as H
from . import prompts as P
from .agent import Session, run_session
from .llm import ChatClient
from .rollout import Rollout, produced_md
from .workbuddy import Sandbox, Task

STAGE_ATTEMPTS = 2
IMPROVER_TURNS = 120
# Generous on purpose: the endpoint is slow under load (~75s per improver turn), and a
# time cap should only catch runaway sessions; the turn cap (upstream: 120) bounds work.
IMPROVER_WALL_S = 36000.0
# Improver sessions read a lot of evidence; every turn re-sends the transcript, so
# a bounded transcript keeps per-call prefill (and endpoint queueing) in check.
IMPROVER_TRANSCRIPT_CAP = 100_000
IMPROVER_KEEP_RECENT = 6
SUBSTRATE_IMPROVER = """\
You are an expert harness engineer working inside a Linux container. Your working directory
contains `context/` with all evidence. Use bash, read_file and write_file to inspect evidence and
edit files. python3 with pandas/openpyxl is available for opening spreadsheets. When done, call
`finish` with the reply the mission asks for.
"""

RolloutFn = Callable[[Task, H.Tree, str], Rollout]


@dataclass
class Runtime:
    client: ChatClient  # improver / selector / reflector model
    rollout: RolloutFn  # (task, tree, label) -> Rollout
    work_dir: Path
    width: int = 2  # concurrency of rollouts and proposals
    log: Callable[[str], None] = print


@dataclass
class Candidate:
    label: str
    tree: H.Tree
    notes: str
    parent: str
    accepted: bool
    error: str | None = None
    session: dict[str, Any] | None = None


@dataclass
class TaskResult:
    task_id: str
    adopted_label: str
    adopted_tree: H.Tree
    rollouts: dict[str, Rollout] = field(default_factory=dict)
    candidates: dict[str, Candidate] = field(default_factory=dict)
    selection: dict[str, Any] = field(default_factory=dict)
    reflection: str = ""
    library_entry: dict[str, str] | None = None
    duration_s: float = 0.0

    def sealed_grades(self) -> dict[str, float | None]:
        return {k: (r.grade.reward if r.grade else None) for k, r in self.rollouts.items()}


# --------------------------------------------------------------------------
# Library


_YAML_MARKERS = frozenset({">", ">-", ">+", "|", "|-", "|+"})


def has_experience(experience: Mapping[str, Any] | None) -> bool:
    """A library entry needs a complete lesson (upstream ``library.has_experience``).

    A value that is only a YAML block marker (``>-``) carries no lesson.
    """
    return isinstance(experience, Mapping) and all(
        isinstance(experience.get(k), str)
        and str(experience[k]).strip()
        and str(experience[k]).strip() not in _YAML_MARKERS
        for k in ("cue", "lesson", "evidence")
    )


_FIELDS = ("cue", "lesson", "evidence", "confidence")


def parse_experience(block: str) -> dict[str, str]:
    """Parse ``key: value`` fields; a value may continue on following lines.

    Handles YAML-style block scalars (``cue: >-`` then indented lines) and
    plain continuation lines, which the upstream one-line parser drops.
    """
    fields: dict[str, list[str]] = {}
    current: str | None = None
    for line in block.strip().splitlines():
        head, sep, rest = line.partition(":")
        key = head.strip().lower().lstrip("-* ").strip("*")
        if sep and key in _FIELDS and not line.startswith((" ", "\t")):
            current = key
            value = rest.strip()
            fields[current] = [] if value in _YAML_MARKERS else [value]
        elif current is not None and line.strip():
            fields[current].append(line.strip())
    return {k: " ".join(v).strip() for k, v in fields.items() if " ".join(v).strip()}


def inventory(tree: Mapping[str, str]) -> str:
    """One-line census of the components actually present in a harness."""
    parts = [rel for rel in H.ALWAYS_ON if tree.get(rel, "").strip()]
    skills = sorted({rel.split("/")[1] for rel in tree if rel.startswith("skills/")})
    scripts = sorted(rel for rel in tree if rel.startswith("scripts/"))
    if skills:
        parts.append("skills: " + ", ".join(skills))
    if scripts:
        parts.append("scripts: " + ", ".join(s.split("/", 1)[1] for s in scripts))
    return "; ".join(parts) or "(empty seed harness)"


class Library:
    """Per-domain library (upstream ``core/library.py`` layout and rules).

    <root>/INDEX.md                                  one section per entry
    <root>/harnesses/<task>/harness/                 the adopted harness tree
    <root>/harnesses/<task>/EXPERIENCE.md            why picked + edits + lesson

    An entry is written only when reflection produced a complete lesson
    (cue, lesson, evidence); text mentioning grader material is refused.
    """

    def __init__(self, root: Path, domain: str = "") -> None:
        self.root = root
        self.domain = domain
        root.mkdir(parents=True, exist_ok=True)

    def entries(self) -> list[str]:
        d = self.root / "harnesses"
        return sorted(p.name for p in d.iterdir()) if d.is_dir() else []

    def add(
        self,
        task_id: str,
        tree: H.Tree,
        experience: Mapping[str, Any] | None,
        *,
        why: str = "",
        label: str = "",
    ) -> bool:
        if not has_experience(experience):
            return False
        assert experience is not None
        text = why + " ".join(str(v) for v in experience.values())
        if H._LEAK.search(text) or any(H._LEAK.search(v) for v in tree.values()):
            return False  # never let grader material into the library
        d = self.root / "harnesses" / task_id
        if d.exists():
            shutil.rmtree(d)
        H.write_dir(tree, d / "harness")
        lines = [
            f"# {task_id}",
            "",
            f"- adopted: `{label}`",
            f"- components: {inventory(tree)}",
            "",
        ]
        if why.strip():
            lines += ["## Why this was chosen", why.strip(), ""]
        if str(experience.get("edits", "")).strip():
            lines += ["## What each edit did", str(experience["edits"]).strip(), ""]
        lines += ["## Transferable lesson"]
        lines += [
            f"- **{f}**: {str(experience[f]).strip()}"
            for f in ("cue", "lesson", "evidence", "confidence")
            if experience.get(f)
        ]
        (d / "EXPERIENCE.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.rebuild_index()
        return True

    def rebuild_index(self) -> None:
        rows = [
            f"# Library — {self.domain or 'this category'}",
            "",
            "Each entry is an earlier task in THIS domain whose harness was chosen, stored with "
            "its FULL component tree and why it was picked. Browse this index, then open the "
            "entries that look relevant to the matter in front of you.",
            "",
        ]
        names = self.entries()
        if not names:
            rows.append("_(empty — this is the first task in this domain)_")
        for name in names:
            ed = self.root / "harnesses" / name
            tree = H.read_dir(ed / "harness")
            cue = ""
            for ln in (ed / "EXPERIENCE.md").read_text(encoding="utf-8").splitlines():
                if ln.startswith("- **cue**:"):
                    cue = ln.split(":", 1)[1].strip()
            rows += [
                f"## `harnesses/{name}/`",
                f"- harness: `harnesses/{name}/harness/` — {inventory(tree)}",
                f"- why:     `harnesses/{name}/EXPERIENCE.md`",
            ]
            if cue:
                rows.append(f"- cue:     {cue}")
            rows.append("")
        (self.root / "INDEX.md").write_text("\n".join(rows), encoding="utf-8")

    def copy_into(self, dest: Path) -> None:
        if not (self.root / "INDEX.md").exists():
            self.rebuild_index()
        shutil.copytree(self.root, dest, dirs_exist_ok=True)


# --------------------------------------------------------------------------
# Evidence trees


def _source_dir(task: Task, dest: Path) -> None:
    """Task input material only (the workspace tarball); tests/ and gold never enter."""
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(task.path / "environment" / "workspace.tar.gz") as tf:
        members = [
            m
            for m in tf.getmembers()
            if m.isfile() and not m.name.lstrip("./").startswith("output")
        ]
        tf.extractall(dest, members=members, filter="data")


def _evidence(
    root: Path,
    task: Task,
    base_tree: H.Tree,
    rollouts: Mapping[str, Rollout],
    pool: Mapping[str, tuple[Candidate, Rollout]],
    library: Library | None,
) -> str:
    if root.exists():
        shutil.rmtree(root)
    ctx = root / "context"
    ctx.mkdir(parents=True)
    (ctx / "task.md").write_text(task.instruction, encoding="utf-8")
    _source_dir(task, ctx / "source")
    H.write_dir(base_tree, ctx / "harness")
    H.write_dir(base_tree, ctx / "base_harness")
    for label, ro in rollouts.items():
        (ctx / "rollouts").mkdir(exist_ok=True)
        (ctx / "deliverables").mkdir(exist_ok=True)
        (ctx / "rollouts" / f"{label}.md").write_text(ro.session.trajectory_md(), encoding="utf-8")
        (ctx / "deliverables" / f"{label}.md").write_text(produced_md(ro), encoding="utf-8")
    for label, (cand, ro) in pool.items():
        d = ctx / "pool" / label
        H.write_dir(cand.tree, d / "harness")
        (d / "rollout.md").write_text(ro.session.trajectory_md(), encoding="utf-8")
        (d / "produced.md").write_text(produced_md(ro), encoding="utf-8")
        (d / "decision_notes.md").write_text(cand.notes or "(none)", encoding="utf-8")
    if library is not None:
        library.copy_into(ctx / "library")
    layout = [
        "    context/task.md                 the request, verbatim",
        "    context/source/                 the material the work is done from",
        "    context/harness/                THE HARNESS YOU EDIT (currently the base)",
        "    context/base_harness/           read-only copy of the base",
        "    context/rollouts/<label>.md     full trajectories under the base harness",
        "    context/deliverables/<label>.md what each base rollout produced",
    ]
    if pool:
        layout.append(
            "    context/pool/<label>/           candidates: harness/, rollout.md, produced.md, "
            "decision_notes.md"
        )
    if library is not None:
        layout.append(
            "    context/library/                earlier tasks' adopted harnesses and lessons "
            "(INDEX.md first)"
        )
    return "\n".join(layout)


# --------------------------------------------------------------------------
# Improver sessions


def improver_session(
    rt: Runtime, task: Task, root: Path, job: str, layout: str, *, harness_out: bool
) -> tuple[H.Tree | None, str, Session]:
    """Run one agentic session over ``root/context`` in a fresh container."""
    with Sandbox(task) as sb:
        sb.put_dir(root, "/work")
        sb.exec("chown -R dev:dev /work", user="root", timeout_s=120)
        session = run_session(
            rt.client,
            sb,
            system=SUBSTRATE_IMPROVER,
            user_prompt=P.mission(job, layout),
            max_turns=IMPROVER_TURNS,
            wall_s=IMPROVER_WALL_S,
            cwd="/work",
            transcript_cap=IMPROVER_TRANSCRIPT_CAP,
            keep_recent=IMPROVER_KEEP_RECENT,
        )
        tree = None
        if harness_out:
            out = root / "_harvest"
            if out.exists():
                shutil.rmtree(out)
            sb.get_dir("/work/context/harness", out)
            tree = H.read_dir(out)
    return tree, session.final, session


def _autorepair(tree: H.Tree) -> H.Tree:
    t = dict(tree)
    for rel in H.ALWAYS_ON:
        t.setdefault(rel, "")
    return {k: v for k, v in t.items() if H.allowed_path(k)}


def run_stage(
    rt: Runtime,
    task: Task,
    label: str,
    job: str,
    base_tree: H.Tree,
    rollouts: Mapping[str, Rollout],
    pool: Mapping[str, tuple[Candidate, Rollout]],
    library: Library | None,
) -> Candidate:
    """Propose/compose with validation and one feedback retry; fall back to parent."""
    feedback = ""
    sessions = []
    for attempt in range(1, STAGE_ATTEMPTS + 1):
        root = rt.work_dir / task.task_id / "stages" / f"{label}-a{attempt}"
        layout = _evidence(root, task, base_tree, rollouts, pool, library)
        tree, notes, session = improver_session(
            rt, task, root, job + feedback, layout, harness_out=True
        )
        sessions.append(session.to_json() | {"steps": len(session.steps)})
        (root / "session.json").write_text(
            json.dumps(session.to_json(), ensure_ascii=False, indent=1), encoding="utf-8"
        )
        if tree is None or session.stop_reason == "llm_error":
            feedback = f"\n\n# PREVIOUS ATTEMPT FAILED\n\n{session.error or 'no harness produced'}"
            continue
        tree = _autorepair(tree)
        try:
            H.validate(tree)
        except ValueError as exc:
            feedback = (
                "\n\n# YOUR PREVIOUS ATTEMPT WAS REJECTED BY VALIDATION\n\n"
                f"{exc}\n\nFix these problems; the harness on disk has been reset to the base."
            )
            rt.log(f"[{task.task_id}] {label} attempt {attempt} invalid: {str(exc)[:200]}")
            continue
        return Candidate(label, tree, notes, "base", True, session={"attempts": sessions})
    return Candidate(
        label,
        dict(base_tree),
        "(fell back to parent)",
        "base",
        False,
        feedback.strip(),
        {"attempts": sessions},
    )


# --------------------------------------------------------------------------
# Selection and reflection

_CHOICE = re.compile(r"```choice\s*\n?\s*([A-Za-z0-9_-]+)\s*\n?```")


def select_final(
    rt: Runtime, task: Task, finals: Mapping[str, Rollout], seed: int
) -> dict[str, Any]:
    labels = list(finals)
    if len(labels) == 1:
        return {"chosen": labels[0], "why": "trivial (single final)", "ids": {labels[0]: "A"}}
    rng = random.Random(seed)
    shuffled = labels[:]
    rng.shuffle(shuffled)
    ids = {label: chr(ord("A") + i) for i, label in enumerate(shuffled)}
    root = rt.work_dir / task.task_id / "stages" / "select"
    if root.exists():
        shutil.rmtree(root)
    ctx = root / "context"
    ctx.mkdir(parents=True)
    (ctx / "task.md").write_text(task.instruction, encoding="utf-8")
    _source_dir(task, ctx / "source")
    for label, ro in finals.items():
        cid = ids[label]
        (ctx / "candidates").mkdir(exist_ok=True)
        (ctx / "candidates" / f"{cid}.md").write_text(produced_md(ro), encoding="utf-8")
        if (ro.run_dir / "output").is_dir():
            shutil.copytree(ro.run_dir / "output", ctx / "candidates" / cid / "output")
    _, reply, session = improver_session(
        rt, task, root, P.select(task.category, len(labels)), "(see above)", harness_out=False
    )
    m = _CHOICE.search(reply)
    inv = {v: k for k, v in ids.items()}
    chosen = inv.get(m.group(1).strip()) if m else None
    return {
        "chosen": chosen or labels[0],
        "fallback": chosen is None,
        "why": reply[:2000],
        "ids": ids,
        "turns": session.turns,
    }


_EXP = re.compile(r"<experience>(.*?)</experience>", re.S)
_EDITS = re.compile(r"<edits>(.*?)</edits>", re.S)


def reflect(
    rt: Runtime,
    task: Task,
    base_tree: H.Tree,
    rollouts: Mapping[str, Rollout],
    pool: Mapping[str, tuple[Candidate, Rollout]],
    chosen: str,
) -> tuple[str, dict[str, str] | None]:
    root = rt.work_dir / task.task_id / "stages" / "reflect"
    layout = _evidence(root, task, base_tree, rollouts, pool, None)
    layout += f"\n\n    ADOPTED (submitted) candidate: {chosen}"
    _, reply, _ = improver_session(
        rt, task, root, P.experience(task.category), layout, harness_out=False
    )
    m = _EXP.search(reply)
    entry: dict[str, str] | None = None
    if m and "NO_ENTRY" not in reply.split("<experience>")[0][-50:]:
        fields = parse_experience(m.group(1))
        if has_experience(fields):
            entry = {
                k: fields[k] for k in ("cue", "lesson", "evidence", "confidence") if k in fields
            }
            edits = _EDITS.search(reply)
            if edits:
                entry["edits"] = edits.group(1).strip()
    return reply, entry


# --------------------------------------------------------------------------
# Task-level recursion


def run_task(
    rt: Runtime, task: Task, base_tree: H.Tree, library: Library, *, k: int = 1, seed: int = 0
) -> TaskResult:
    started = time.monotonic()
    res = TaskResult(task.task_id, "base", dict(base_tree))
    pool_exec = concurrent.futures.ThreadPoolExecutor(max(1, rt.width))

    def roll(tree: H.Tree, label: str) -> Rollout:
        rt.log(f"[{task.task_id}] rollout {label} start")
        ro = rt.rollout(task, tree, label)
        rt.log(
            f"[{task.task_id}] rollout {label} done: delivered={ro.delivered} "
            f"turns={ro.session.turns} {ro.duration_s:.0f}s"
        )
        return ro

    try:
        base_labels = [f"base{i}" for i in range(1, k + 1)]
        for label, ro in zip(
            base_labels, pool_exec.map(lambda lb: roll(base_tree, lb), base_labels), strict=True
        ):
            res.rollouts[label] = ro
        base_ro = {lb: res.rollouts[lb] for lb in base_labels}

        prop_jobs = [
            (f"inv{i}", P.propose("INV", task.category, k=k, index=i)) for i in range(1, k + 1)
        ]
        prop_jobs += [
            (f"dom{i}", P.propose("DOM", task.category, k=k, index=i)) for i in range(1, k + 1)
        ]

        def propose_and_probe(job: tuple[str, str]) -> tuple[Candidate, Rollout]:
            label, prompt = job
            rt.log(f"[{task.task_id}] propose {label}")
            cand = run_stage(rt, task, label, prompt, base_tree, base_ro, {}, library)
            rt.log(
                f"[{task.task_id}] {label} accepted={cand.accepted}: "
                f"{H.diff_summary(base_tree, cand.tree)!r}"
            )
            return cand, roll(cand.tree, label)

        pool: dict[str, tuple[Candidate, Rollout]] = {}
        for cand, ro in pool_exec.map(propose_and_probe, prop_jobs):
            pool[cand.label] = (cand, ro)
            res.candidates[cand.label] = cand
            res.rollouts[cand.label] = ro

        agg_jobs = [(f"agg{i}", P.aggregate(task.category, k=k, index=i)) for i in range(1, k + 1)]

        def compose_and_probe(job: tuple[str, str]) -> tuple[Candidate, Rollout]:
            label, prompt = job
            rt.log(f"[{task.task_id}] compose {label}")
            cand = run_stage(rt, task, label, prompt, base_tree, base_ro, pool, library)
            rt.log(
                f"[{task.task_id}] {label} accepted={cand.accepted}: "
                f"{H.diff_summary(base_tree, cand.tree)!r}"
            )
            return cand, roll(cand.tree, label)

        finals: dict[str, Rollout] = {}
        for cand, ro in pool_exec.map(compose_and_probe, agg_jobs):
            res.candidates[cand.label] = cand
            res.rollouts[cand.label] = ro
            finals[cand.label] = ro

        res.selection = select_final(rt, task, finals, seed)
        chosen = res.selection["chosen"]
        res.adopted_label = chosen
        res.adopted_tree = res.candidates[chosen].tree
        all_pool = {**pool, **{lb: (res.candidates[lb], finals[lb]) for lb in finals}}
        res.reflection, res.library_entry = reflect(rt, task, base_tree, base_ro, all_pool, chosen)
        library.add(
            task.task_id,
            res.adopted_tree,
            res.library_entry,
            why=str(res.selection.get("why", "")),
            label=chosen,
        )
    finally:
        pool_exec.shutdown(wait=True)
    res.duration_s = time.monotonic() - started
    return res


def cleanup_containers() -> None:
    """Remove the task containers started by this process (see workbuddy.OWNER)."""
    from .workbuddy import cleanup_stale_containers

    cleanup_stale_containers()
