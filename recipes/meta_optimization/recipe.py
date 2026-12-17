"""Meta-optimization with separate X and Y suites at each layer.

    .venv/bin/python -m recipes.meta_optimization.recipe --out /tmp/meta

The inner loop tunes a classification threshold using initial_step and decay.
Its X and Y suites evaluate training and held-out cases within one task.

The outer loop searches over the two hyperparameters. Its trusted evaluator
can read child Y under the nesting policy. Outer X averages the retained inner
scores across training tasks. Outer Y measures the same settings on held-out
tasks and stays sealed from the outer method. Retention compares settings by Y.
"""

from __future__ import annotations

import argparse
import asyncio
import math
import random
from pathlib import Path

from recurva import (
    Budget,
    Candidate,
    Commit,
    Controls,
    EvaluationRecord,
    Experiment,
    InnerLayer,
    LayerDefinition,
    Limit,
    MethodBase,
    NestingPolicy,
    primary_metric,
    retain_best,
)

# Replace with training and held-out tasks, each with its own split of cases.
TASKS = {"a": 22.0, "b": 41.0, "c": 58.0, "d": 77.0, "e": 35.0, "f": 66.0}
TRAIN_TASKS = ["a", "b", "c", "d"]
HELDOUT_TASKS = ["e", "f"]


def cases(task: str, split: str, n: int = 50) -> list[tuple[float, bool]]:
    rng = random.Random(f"{task}:{split}")
    threshold = TASKS[task]
    return [(x, x >= threshold) for x in (rng.uniform(0, 100) for _ in range(n))]


# ---------------------------------------------------------------------------
# Inner loop. Run single-layer search with hyperparameters from the parent.


class Accuracy:
    def __init__(self, split: str) -> None:
        self.split = split

    async def evaluate(self, cand, ctx):
        t = float(ctx.read_json(cand.targets["policy"])["threshold"])
        data = cases(ctx.params["task"], self.split)
        acc = sum((x >= t) == label for x, label in data) / len(data)
        return EvaluationRecord(metrics={"accuracy": acc})


def checked_x(ctx):
    """Return X feedback by candidate ID, including a check on the final batch."""
    views = {}
    for view in ctx.views():
        if view.failed:
            raise RuntimeError(f"Missing X feedback for {view.candidate_id}, see eval.failed")
        views[view.candidate_id] = view.payload
    return views


class InnerSearch(MethodBase):
    def __init__(self) -> None:
        self.step_size: float | None = None

    def state(self):
        return {"step_size": self.step_size}

    def load_state(self, state):
        self.step_size = state["step_size"]

    async def step(self, ctx):
        if self.step_size is None:
            self.step_size = float(ctx.params["initial_step"])
        views = checked_x(ctx)
        if views:
            # max keeps the first tie in commit order, independent of evaluator latency.
            best = max(ctx.candidates(), key=lambda c: views[c.id]["train"]["metrics"]["accuracy"])
            center = float(ctx.read_json(best.targets["policy"])["threshold"])
            self.step_size *= float(ctx.params["decay"])
        else:
            center = float(ctx.read_json(ctx.targets.base("policy"))["threshold"])
        proposals = [center - self.step_size, center + self.step_size]
        if not views:
            proposals.insert(0, center)
        return Commit([Candidate({"policy": ctx.put_json({"threshold": t})}) for t in proposals])

    async def finalize(self, ctx):
        checked_x(ctx)


def inner_layer() -> LayerDefinition:
    return LayerDefinition(
        name="inner",
        targets={"policy": {"threshold": 50.0}},
        method=InnerSearch,
        x={"train": Accuracy("train")},
        y={"heldout": Accuracy("heldout")},
        objective_x=primary_metric("accuracy"),
        objective_y=primary_metric("accuracy"),
        retention=retain_best,
        controls=Controls(max_steps=3),  # Give each strategy the same three steps.
        params={"initial_step": 10.0, "decay": 0.5},
    )


# ---------------------------------------------------------------------------
# Outer loop. Search over hyperparameters.


def delivered_y(child) -> float:
    """Only compare complete searches with a retained, scored threshold."""
    if child["status"] != "completed":
        raise RuntimeError(f"{child.run_id} {child['status']}: {child['error']}")
    scores = child["objective_y"]
    if not child["retained"] or any(v is None or not math.isfinite(v) for v in scores.values()):
        raise RuntimeError(f"Incomplete Y scores for {child.run_id}")
    return scores[child["retained"][0]]


def retain_complete(scored, baseline):
    """A missing validation task invalidates the strategy comparison."""
    for item in scored:
        if item.objective is None or not math.isfinite(item.objective):
            raise RuntimeError(f"Incomplete outer Y for {item.candidate.id}, see eval.failed")
    return retain_best(scored, baseline)


class InnerProcessQuality:
    """Run the inner loop once per task with the candidate hyperparameters.

    Use training tasks for outer X and held-out tasks for outer Y.
    """

    def __init__(self, tasks: list[str]) -> None:
        self.tasks = tuple(tasks)

    async def evaluate(self, cand, ctx):
        meta = ctx.read_json(cand.targets["meta"])
        # The evaluator owns the task identity, even when a proposal has extra keys.
        params = {key: meta[key] for key in ("initial_step", "decay")}
        children = await ctx.children.gather(
            *(ctx.children.run("inner", params={**params, "task": t}, label=t) for t in self.tasks)
        )
        per_task = {t: delivered_y(c) for t, c in zip(self.tasks, children, strict=True)}
        return EvaluationRecord(
            metrics={
                "inner_delivered_y": sum(per_task.values()) / len(per_task),
                "inner_delivered_y_spread": max(per_task.values()) - min(per_task.values()),
            },
            cases=[{"task": t, "inner_delivered_y": v} for t, v in per_task.items()],
        )


class MetaSearch(MethodBase):
    """Guide search with outer X, the inner results on training tasks."""

    async def step(self, ctx):
        if ctx.step == 1:
            grid = [
                (f"g{i}", s, d)
                for i, (s, d) in enumerate(((5.0, 0.3), (5.0, 0.8), (20.0, 0.3), (20.0, 0.8)), 1)
            ]
        else:
            views = checked_x(ctx)
            best = max(
                ctx.candidates(),
                key=lambda c: views[c.id]["train_tasks"]["metrics"]["inner_delivered_y"],
            )
            m = ctx.read_json(best.targets["meta"])
            # Halve the search radius on each refinement, even if the center ties.
            radius = 0.5 ** (ctx.step - 2)
            grid = [
                (role, m["initial_step"] * (1 + offset * radius), m["decay"])
                for role, offset in (("shrink", -0.3), ("grow", 0.4))
            ]
        # Use stable roles (g1..g4, shrink, grow) and store values in metadata.
        return Commit(
            [
                Candidate(
                    {"meta": ctx.put_json({"initial_step": s, "decay": d})},
                    name=role,
                    metadata={"initial_step": s, "decay": d},
                )
                for role, s, d in grid
            ]
        )

    async def finalize(self, ctx):
        checked_x(ctx)


def definitions() -> LayerDefinition:
    tasks = TRAIN_TASKS + HELDOUT_TASKS
    if not TRAIN_TASKS or not HELDOUT_TASKS or len(set(tasks)) != len(tasks):
        raise ValueError("Training and held-out tasks must be nonempty, unique and disjoint")
    return LayerDefinition(
        name="meta",
        goal="Find search settings that make the inner improvement process deliver more.",
        targets={"meta": {"initial_step": 10.0, "decay": 0.5}},
        method=MetaSearch,
        x={"train_tasks": InnerProcessQuality(TRAIN_TASKS)},
        y={"heldout_tasks": InnerProcessQuality(HELDOUT_TASKS)},  # Sealed from MetaSearch.
        objective_x=primary_metric("inner_delivered_y"),
        objective_y=primary_metric("inner_delivered_y"),
        retention=retain_complete,
        controls=Controls(max_steps=3, eval_concurrency=2),
        inner={
            "inner": InnerLayer(
                inner_layer(),
                # The trusted evaluator reads child Y. The outer method sees only outer X.
                NestingPolicy(
                    observe=frozenset({"status", "retained", "y", "cost"}),
                    mutate=frozenset({"params"}),
                    # Each candidate needs an inner run for every task.
                    # Total cost scales with candidates, tasks and cost per run.
                    # A hard limit here cancels only the child that exceeds it.
                    # For paid model calls, consider a cost_usd limit.
                    budget=Budget({"evaluations": Limit(40, "hard")}),
                ),
            )
        },
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    result = asyncio.run(Experiment(args.out).run(definitions()))
    if result.status not in ("completed", "stopped"):
        raise SystemExit(f"{result.status}: {result.error or 'see events.jsonl'}")
    names = {c.id: f"s{c.step}:{c.name}" for c in result.candidates}  # names repeat across steps
    print("outer X (train tasks):", {names[k]: v for k, v in result.objective_x.items()})
    print("outer Y* (held-out tasks):", {names[k]: v for k, v in result.objective_y.items()})
    print("retained:", [names[r] for r in result.retained])


if __name__ == "__main__":
    main()
