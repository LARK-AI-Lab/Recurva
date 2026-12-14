"""Post-hoc evaluation of adopted harnesses on a held-out split (default: test).

    .venv/bin/python -m examples.harness2.evaluate \
        --runs <out>/data-file-ops <out>/doc-ops ... --split test --out <out>/test-eval

Itself a one-layer Recurva experiment: every adopted harness (one per stream
task, read from the stream experiments' logs) and the seed harness of each
category are candidates; the only suite is Y = a rollout plus grading on every
task of the candidate's category in the chosen split, averaged. Nothing here
feeds back into any algorithm: the test split is never used for decisions.

Smoke test of the real path (one rollout + grading of the seed harness):

    .venv/bin/python -m examples.harness2.evaluate --base-only \
        --categories data-file-ops --limit 1 --out /tmp/h2-smoke
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

from recurva import (
    Candidate,
    Commit,
    Controls,
    EvaluationRecord,
    Experiment,
    LayerDefinition,
    MethodBase,
    OpenAIProvider,
    Snapshot,
    Store,
    TreeValue,
    primary_metric,
    retain_none,
)

from . import harness as H
from . import splits
from . import workbuddy as wb
from .agent import SHUTDOWN
from .llm import endpoint_prefix, load_dotenv
from .recipe import Hooks, _usage, ctx_client
from .recursion import cleanup_containers


def adopted_harnesses(run_dirs: list[Path]) -> list[dict[str, Any]]:
    """(task, category, harness files) of every finished inner run in these experiments."""
    out = []
    for d in run_dirs:
        store = Store(d / "experiment" if (d / "experiment").is_dir() else d)
        for ev in store.events():
            if ev["type"] != "run.finished" or ev.get("layer") != "task":
                continue
            outputs = ev.get("outputs") or {}
            snap = outputs.get("adopted_harness")
            if not snap:
                continue
            harness = store.read_tree_text(Snapshot.from_json(snap["$snapshot"]))
            task = outputs["task_id"]
            out.append(
                {
                    "task": task,
                    "category": wb.load_task(task).category,
                    "label": outputs.get("adopted_label"),
                    "harness": harness,
                }
            )
    return out


class Submit(MethodBase):
    """One step: commit every harness to evaluate (names are task ids / base:<category>)."""

    def __init__(self, entries: list[dict[str, Any]]) -> None:
        self.entries = entries

    async def step(self, ctx):
        return Commit(
            [
                Candidate(
                    {"harness": ctx.put_tree(e["harness"])},
                    name=e["name"],
                    metadata={"task": e.get("task"), "category": e["category"]},
                )
                for e in self.entries
            ]
        )


class HeldOut:
    """Y: rollout + grading of the candidate harness on every task of its category."""

    def __init__(
        self, split: str, limit: int | None, hooks: Hooks, out: Path, slots: int, repeats: int = 1
    ) -> None:
        self.split, self.limit, self.hooks, self.out = split, limit, hooks, out
        self.repeats = max(1, repeats)
        self._slots_n = slots
        self._slots: asyncio.Semaphore | None = None

    async def evaluate(self, cand, ctx):
        if self._slots is None:
            self._slots = asyncio.Semaphore(self._slots_n)
        category = cand.metadata["category"]
        tasks = splits.load()["by_category"][category][self.split][: self.limit]
        tree = ctx.read_tree_text(cand.targets["harness"])

        async def one(task_id: str, rep: int) -> tuple[str, int, float | None]:
            executor = self.hooks.client(ctx)
            judge = self.hooks.client(ctx)
            run_dir = self.out / "rollouts" / cand.name / task_id
            if self.repeats > 1:
                run_dir = run_dir / f"r{rep}"
            async with self._slots:  # type: ignore[union-attr]
                ro = await asyncio.to_thread(
                    self.hooks.execute,
                    self.hooks.load_task(task_id),
                    tree,
                    label=f"{cand.name}@{task_id}#{rep}",
                    run_dir=run_dir,
                    client=executor,
                    judge=judge,
                )
            for c, src in ((executor, "executor"), (judge, "judge")):
                if not getattr(c, "charged_live", False):
                    ctx.usage(_usage(c), source=src)
            reward = ro.grade.reward if ro.grade else None
            ctx.heartbeat(task=task_id, rep=rep, reward=reward)
            return task_id, rep, reward

        done = await asyncio.gather(*(one(t, r) for t in tasks for r in range(self.repeats)))
        per_task: dict[str, list[float]] = {t: [] for t in tasks}
        for t, _, v in done:
            if v is not None:
                per_task[t].append(v)
        # a task's score is the mean over its repeats; the harness' score the mean over tasks
        task_means = [sum(v) / len(v) for v in per_task.values() if v]
        scored = [v for _, _, v in done if v is not None]
        return EvaluationRecord(
            metrics={
                "reward_mean": sum(task_means) / len(task_means) if task_means else 0.0,
                "graded": float(len(scored)),
                "tasks": float(len(tasks)),
                "repeats": float(self.repeats),
            },
            cases=[{"task": t, "rep": r, "reward": v} for t, r, v in done],
        )


def definitions(entries, split, limit, hooks, out, slots, repeats: int = 1) -> LayerDefinition:
    return LayerDefinition(
        name="evaluate",
        goal=f"Score adopted harnesses on the {split} split (post hoc, no decisions).",
        targets={"harness": TreeValue(dict(H.SEED))},
        method=lambda: Submit(entries),
        y={split: HeldOut(split, limit, hooks, out, slots, repeats)},
        objective_y=primary_metric("reward_mean"),
        retention=retain_none,
        controls=Controls(max_steps=1, eval_concurrency=max(1, len(entries))),
    )


def _per_task(cases) -> dict[str, float | None]:
    by: dict[str, list[float]] = {}
    for x in cases:
        by.setdefault(x["task"], [])
        if x["reward"] is not None:
            by[x["task"]].append(x["reward"])
    return {t: (sum(v) / len(v) if v else None) for t, v in by.items()}


def _per_rep(cases) -> dict[str, list[float | None]]:
    out: dict[str, list[float | None]] = {}
    for x in sorted(cases, key=lambda c: (c["task"], c.get("rep", 0))):
        out.setdefault(x["task"], []).append(x["reward"])
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=Path, nargs="*", default=[], help="stream experiment dirs")
    ap.add_argument("--split", default="test", choices=("test", "val", "stream"))
    ap.add_argument("--categories", default="", help="comma list; default: those of --runs")
    ap.add_argument("--base-only", action="store_true", help="evaluate only the seed harness")
    ap.add_argument("--limit", type=int, default=None, help="at most N tasks per category")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--docker-slots", type=int, default=32)
    ap.add_argument("--model-concurrency", type=int, default=32)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--only", default="", help="comma list of harness names to evaluate")
    ap.add_argument(
        "--repeats", type=int, default=1, help="independent rollouts per (harness, task)"
    )
    args = ap.parse_args()
    load_dotenv(".env")

    entries = [] if args.base_only else adopted_harnesses(args.runs)
    for e in entries:
        e["name"] = e["task"]
    categories = (
        args.categories.split(",") if args.categories else sorted({e["category"] for e in entries})
    )
    entries += [{"name": f"base:{c}", "category": c, "harness": dict(H.SEED)} for c in categories]
    if args.only:
        keep = set(args.only.split(","))
        entries = [e for e in entries if e["name"] in keep]

    model = OpenAIProvider.from_env(
        os.environ.get("H2_MODEL", "deepseek-v4.1-flash-1017"),
        # H2_ENDPOINT=backup uses BACKUP_LLM_BASE_URL / BACKUP_LLM_API_KEY from .env
        prefix=endpoint_prefix(),
        # Liveness limits, set generously: queueing + prefill of a long prompt may
        # take many minutes before the first byte; once streaming, 10 minutes of
        # silence counts as a hung request.
        first_byte_timeout_s=1800.0,
        idle_timeout_s=600.0,
        request_timeout_s=3600.0,
        max_concurrency=args.model_concurrency,
    )
    exp = Experiment(args.out / "experiment", models={"default": model})
    exp.on_shutdown(SHUTDOWN.set)
    exp.on_shutdown(cleanup_containers)
    hooks = Hooks(client=ctx_client)
    started = time.monotonic()
    try:
        result = asyncio.run(
            exp.run(
                definitions(
                    entries,
                    args.split,
                    args.limit,
                    hooks,
                    args.out,
                    args.docker_slots,
                    args.repeats,
                ),
                resume=args.resume,
            )
        )
    finally:
        cleanup_containers()
    rows = {}
    for c in result.candidates:
        rec = result.y.get(c.id, {}).get(args.split)
        rows[c.name] = {
            "category": c.metadata["category"],
            "reward_mean": rec.metrics["reward_mean"] if rec else None,
            "per_task": _per_task(rec.cases) if rec else {},
            "per_rep": _per_rep(rec.cases) if rec else {},
        }
    report = {
        "split": args.split,
        "status": result.status,
        "wall_s": round(time.monotonic() - started, 1),
        "cost": dict(result.cost),
        "harnesses": rows,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"{args.split}_summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
