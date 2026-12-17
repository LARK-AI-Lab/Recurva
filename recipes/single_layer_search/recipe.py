"""Single-layer search guided by X, with held-out Y for evaluation and retention.

    .venv/bin/python -m recipes.single_layer_search.recipe --out /tmp/sls

Find the decision threshold of a one-dimensional classifier. The target is {"threshold": t}.
"""

from __future__ import annotations

import argparse
import asyncio
import random
from pathlib import Path

from recurva import (
    Candidate,
    Commit,
    Controls,
    EvaluationRecord,
    Experiment,
    LayerDefinition,
    MethodBase,
    primary_metric,
    retain_best,
)

TRUE_THRESHOLD = 63.0


def make_cases(seed: int, n: int) -> list[tuple[float, bool]]:
    """Generate a reproducible sample of labeled cases."""
    # Replace with training or held-out cases from your task.
    rng = random.Random(seed)
    cases = []
    for _ in range(n):
        x = rng.uniform(0, 100)
        label = x >= TRUE_THRESHOLD
        if rng.random() < 0.05:  # a little label noise
            label = not label
        cases.append((x, label))
    return cases


class Accuracy:
    """Score a threshold on one split. X and Y use separate sets of cases."""

    def __init__(self, cases: list[tuple[float, bool]], *, per_case: bool) -> None:
        self.cases = cases
        self.per_case = per_case  # Only X reports individual errors.

    async def evaluate(self, cand, ctx):
        t = float(ctx.read_json(cand.targets["policy"])["threshold"])
        results = [((x >= t) == label, x, label) for x, label in self.cases]
        acc = sum(ok for ok, _, _ in results) / len(results)
        cases = (
            [{"x": round(x, 2), "label": label} for ok, x, label in results if not ok]
            if self.per_case
            else []
        )
        return EvaluationRecord(metrics={"accuracy": acc}, cases=cases)


def checked_x(ctx):
    """Return X feedback by candidate ID, including a check on the final batch."""
    views = {}
    for view in ctx.views():
        if view.failed:
            raise RuntimeError(f"Missing X feedback for {view.candidate_id}, see eval.failed")
        views[view.candidate_id] = view.payload
    return views


class CoordinateSearch(MethodBase):
    """Search around the best threshold on X, shrinking the step size each round.

    Submit the starting threshold at step one to establish a baseline on Y.
    """

    def __init__(self) -> None:
        self.step_size = 16.0

    def state(self):
        return {"step_size": self.step_size}

    def load_state(self, state):
        self.step_size = float(state["step_size"])

    async def step(self, ctx):
        views = checked_x(ctx)
        if views:
            # max keeps the first tie in commit order, independent of evaluator latency.
            best = max(ctx.candidates(), key=lambda c: views[c.id]["train"]["metrics"]["accuracy"])
            center = float(ctx.read_json(best.targets["policy"])["threshold"])
            self.step_size /= 2
        else:
            center = float(ctx.read_json(ctx.targets.base("policy"))["threshold"])
        proposals = [("lower", center - self.step_size), ("upper", center + self.step_size)]
        if not views:
            proposals.insert(0, ("center", center))  # the base, as a Y baseline
        ctx.metric("search/step_size", self.step_size)  # Track step size.
        # Use stable names for the curves and put threshold values in metadata.
        return Commit(
            [
                Candidate(
                    {"policy": ctx.put_json({"threshold": t})}, name=role, metadata={"threshold": t}
                )
                for role, t in proposals
            ]
        )

    async def finalize(self, ctx):
        checked_x(ctx)


def definitions(steps: int = 6) -> LayerDefinition:
    return LayerDefinition(
        name="search",
        goal="Find the classification threshold.",
        targets={"policy": {"threshold": 50.0}},
        method=CoordinateSearch,
        x={"train": Accuracy(make_cases(1, 60), per_case=True)},
        y={"heldout": Accuracy(make_cases(2, 60), per_case=False)},
        objective_x=primary_metric("accuracy"),
        objective_y=primary_metric("accuracy"),
        retention=retain_best,  # Compare Y scores outside the method.
        controls=Controls(max_steps=steps),
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    result = asyncio.run(Experiment(args.out).run(definitions()))
    if result.status not in ("completed", "stopped"):
        raise SystemExit(f"{result.status}: {result.error or 'see events.jsonl'}")
    by_id = {c.id: c for c in result.candidates}
    retained = [by_id[r].metadata["threshold"] for r in result.retained]
    print("status:", result.status, "retained threshold:", retained)


if __name__ == "__main__":
    main()
