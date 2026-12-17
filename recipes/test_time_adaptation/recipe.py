"""Adapt to one instance using only execution evidence (X) to choose a candidate.

    .venv/bin/python -m recipes.test_time_adaptation.recipe --out /tmp/tta

This follows the inner loop of Harness². The task is to sort a fixed list.
The target {"passes": n} sets the number of bubble sort passes. Each execution yields
  * X, the output list and execution trace, without a score
  * Y, agreement with the correct answer, sealed from the method
"""

from __future__ import annotations

import argparse
import asyncio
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
    retain_none,
)

INSTANCE = [9, 3, 7, 1, 8, 2, 6, 4, 5, 0]  # Replace with a benchmark instance.


def bubble(values: list[int], passes: int) -> tuple[list[int], list[str]]:
    out, trace = list(values), []
    for p in range(passes):
        swaps = 0
        for i in range(len(out) - 1):
            if out[i] > out[i + 1]:
                out[i], out[i + 1] = out[i + 1], out[i]
                swaps += 1
        trace.append(f"pass {p + 1}: {swaps} swaps")
    return out, trace


class Solve:
    """Execute each candidate once and share its result across both evaluators."""

    async def execute(self, cand, ctx):
        # Replace with a containerized agent run and a grader for a real task.
        passes = int(ctx.read_json(cand.targets["strategy"])["passes"])
        output, trace = bubble(INSTANCE, passes)
        grade = sum(a == b for a, b in zip(output, sorted(INSTANCE), strict=True)) / len(INSTANCE)
        return {"output": output, "trace": trace, "grade": grade}


class Evidence:
    """Expose the execution evidence through X without revealing the grade."""

    async def evaluate(self, cand, ctx):
        ex = await ctx.execution()
        return EvaluationRecord(
            metrics={"delivered": 1.0}, diagnostics={"output": ex["output"], "trace": ex["trace"]}
        )


class Grade:
    """Record the sealed Y score from the same execution."""

    async def evaluate(self, cand, ctx):
        ex = await ctx.execution()
        return EvaluationRecord(metrics={"grade": ex["grade"]})


def inversions(values: list[int]) -> int:
    return sum(a > b for i, a in enumerate(values) for b in values[i + 1 :])


class AdaptOnInstance(MethodBase):
    """Run a baseline, propose variants and select by counting inversions in the output.

    This mirrors the score-blind choice an LLM makes from deliverables in Harness².
    """

    async def step(self, ctx):
        views = {v.candidate_id: v for v in ctx.feedback.views()}
        for view in views.values():
            if view.failed:
                raise RuntimeError(f"Missing evidence for {view.candidate_id}, see eval.failed")
        cands = {c.id: c for c in ctx.candidates()}

        def passes(cid: str) -> int:
            return int(ctx.read_json(cands[cid].targets["strategy"])["passes"])

        if ctx.step == 1:
            return Commit([Candidate({"strategy": ctx.put_json({"passes": 1})}, name="base")])
        if ctx.step == 2:
            base = passes(next(iter(cands)))
            variants = [("plus1", base + 1), ("times4", base * 4)]  # Stable role names.
            return Commit(
                [
                    Candidate({"strategy": ctx.put_json({"passes": n})}, name=role)
                    for role, n in variants
                ]
            )

        def self_check(cid: str) -> tuple[int, int]:
            out = views[cid].payload["evidence"]["diagnostics"]["output"]
            return (inversions(out), passes(cid))  # Break ties by cost.

        for cid in views:  # Compare the method's inversion count with Y in the report.
            ctx.metric(f"self_check/{cands[cid].name}/inversions", self_check(cid)[0])
        adopted = min(views, key=self_check)
        ctx.outputs.update({"adopted": adopted, "adopted_name": cands[adopted].name})
        return Commit([], stop=True, summary={"adopted": cands[adopted].name})


def definitions() -> LayerDefinition:
    return LayerDefinition(
        name="adapt",
        goal="Do as well as possible on this one instance.",
        targets={"strategy": {"passes": 1}},
        method=AdaptOnInstance,
        execute=Solve(),
        x={"evidence": Evidence()},
        y={"grade": Grade()},
        objective_y=primary_metric("grade"),
        retention=retain_none,  # Only the method chooses. Y is for inspection.
        controls=Controls(max_steps=3),
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    result = asyncio.run(Experiment(args.out).run(definitions()))
    if result.status not in ("completed", "stopped"):
        raise SystemExit(f"{result.status}: {result.error or 'see events.jsonl'}")
    names = {c.id: c.name for c in result.candidates}
    print("adopted:", result.outputs.get("adopted_name"))
    print("sealed Y (developer view):", {names[k]: v for k, v in result.objective_y.items()})


if __name__ == "__main__":
    main()
