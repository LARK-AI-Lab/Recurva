"""Evaluate adopted and seed harnesses on a fixed split without feeding scores back."""

from __future__ import annotations

import argparse
import asyncio
import json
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
from .llm import LLMError, configured_model, endpoint_prefix, load_dotenv
from .recipe import Config, Hooks, checked_plan, ctx_client, held_out_case
from .recursion import cleanup_containers


def adopted_harnesses(run_dirs: list[Path]) -> list[dict[str, Any]]:
    """(task, category, harness files) of every finished inner run in these experiments."""
    out = []
    for d in run_dirs:
        root = d / "experiment" if (d / "experiment").is_dir() else d
        if not (root / "events.jsonl").is_file():
            raise FileNotFoundError(f"No experiment log in {root}")
        store = Store(root)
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
        if repeats < 1:
            raise ValueError("repeats must be positive")
        self.cfg = Config(out, docker_slots=slots, hooks=hooks)
        self.repeats = repeats
        self.tasks = {c: parts[split][:limit] for c, parts in splits.load()["by_category"].items()}

    async def evaluate(self, cand, ctx):
        category = cand.metadata["category"]
        tasks = self.tasks[category]
        tree = ctx.read_tree_text(cand.targets["harness"])

        async def one(task_id: str, rep: int) -> dict[str, Any]:
            # The single commit gives each harness a stable index. Display names
            # such as base:doc-ops are not portable directory names.
            run_dir = self.cfg.out / "rollouts" / f"c{cand.index}" / task_id
            if self.repeats > 1:
                run_dir = run_dir / f"r{rep}"
            case = await held_out_case(
                self.cfg,
                ctx,
                tree,
                task_id,
                label=f"{cand.name}@{task_id}#{rep}",
                run_dir=run_dir,
                rep=rep,
            )
            ctx.heartbeat(**case)
            return case

        done = await asyncio.gather(*(one(t, r) for t in tasks for r in range(self.repeats)))
        scored = [c["reward"] for c in done if c["reward"] is not None]
        metrics = {
            "graded": float(len(scored)),
            "tasks": float(len(tasks)),
            "repeats": float(self.repeats),
        }
        # Every task has the same number of repeats. Never shrink the denominator.
        if scored and len(scored) == len(done):
            metrics["reward_mean"] = sum(scored) / len(scored)
        return EvaluationRecord(metrics=metrics, cases=done)


def definitions(entries, split, limit, hooks, out, slots, repeats: int = 1) -> LayerDefinition:
    evaluator = HeldOut(split, limit, hooks, out, slots, repeats)
    categories = {e["category"] for e in entries}
    return LayerDefinition(
        name="evaluate",
        goal=f"Score adopted harnesses on the {split} split (post hoc, no decisions).",
        targets={"harness": TreeValue(dict(H.SEED))},
        method=lambda: Submit(entries),
        y={split: evaluator},
        params={
            "split": split,
            "limit": limit,
            "repeats": repeats,
            "tasks": {c: evaluator.tasks[c] for c in sorted(categories)},
            "harnesses": [
                {"name": e["name"], "category": e["category"], "digest": H.digest(e["harness"])}
                for e in entries
            ],
        },
        objective_y=primary_metric("reward_mean"),
        retention=retain_none,
        controls=Controls(max_steps=1, eval_concurrency=max(1, len(entries))),
    )


def _per_task(cases) -> dict[str, float | None]:
    return {t: (sum(v) / len(v) if None not in v else None) for t, v in _per_rep(cases).items()}


def _per_rep(cases) -> dict[str, list[float | None]]:
    out: dict[str, list[float | None]] = {}
    for x in sorted(cases, key=lambda c: (c["task"], c.get("rep", 0))):
        out.setdefault(x["task"], []).append(x["reward"])
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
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
    if min(args.repeats, args.docker_slots, args.model_concurrency) < 1:
        ap.error("repeats and concurrency limits must be positive")
    if args.limit is not None and args.limit < 1:
        ap.error("--limit must be positive")
    load_dotenv(".env")

    by_category = splits.load()["by_category"]
    categories = [c.strip() for c in args.categories.split(",")] if args.categories else []
    if set(categories) - by_category.keys():
        ap.error(f"unknown category; choose from {', '.join(sorted(by_category))}")
    entries = [] if args.base_only else adopted_harnesses(args.runs)
    if categories:
        entries = [e for e in entries if e["category"] in categories]
    else:
        categories = sorted({e["category"] for e in entries})
    if args.runs and not args.base_only and not entries:
        ap.error("no adopted harnesses match --runs and --categories; use --base-only for the seed")
    for e in entries:
        e["name"] = e["task"]
    entries += [{"name": f"base:{c}", "category": c, "harness": dict(H.SEED)} for c in categories]
    if args.only:
        keep = {name.strip() for name in args.only.split(",")}
        unknown = keep - {e["name"] for e in entries}
        if unknown:
            ap.error(f"unknown harnesses in --only: {', '.join(sorted(unknown))}")
        entries = [e for e in entries if e["name"] in keep]
    if not entries:
        ap.error("no harnesses selected; supply --runs or --base-only with --categories")
    if len({e["name"] for e in entries}) != len(entries):
        ap.error("duplicate harness names; evaluate different runs of the same task separately")

    try:
        model_id = configured_model()
    except LLMError as exc:
        ap.error(str(exc))
    model = OpenAIProvider.from_env(
        model_id,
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
    layer = definitions(
        entries,
        args.split,
        args.limit,
        hooks,
        args.out,
        args.docker_slots,
        args.repeats,
    )
    try:
        layer = checked_plan(exp, layer, model=model_id, resume=args.resume)
    except ValueError as exc:
        ap.error(str(exc))
    started = time.monotonic()
    try:
        result = asyncio.run(exp.run(layer, resume=args.resume))
    finally:
        cleanup_containers()
    rows = {}
    for c in result.candidates:
        rec = result.y.get(c.id, {}).get(args.split)
        tasks = layer.params["tasks"][c.metadata["category"]]
        expected = len(tasks) * args.repeats
        graded = int(rec.metrics["graded"]) if rec else 0
        rows[c.name] = {
            "category": c.metadata["category"],
            "graded": graded,
            "expected": expected,
            "reward_mean": rec.metrics.get("reward_mean") if rec and graded == expected else None,
            "per_task": _per_task(rec.cases) if rec else {},
            "per_rep": _per_rep(rec.cases) if rec else {},
        }
    status = result.status
    if status == "completed" and (
        not rows or any(row["reward_mean"] is None for row in rows.values())
    ):
        status = "incomplete"
    report = {
        "split": args.split,
        "status": status,
        "wall_s": round(time.monotonic() - started, 1),
        "cost": dict(result.cost),
        "harnesses": rows,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"{args.split}_summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if status != "completed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
