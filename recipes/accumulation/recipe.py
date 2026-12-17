"""Accumulate lessons across tasks while adapting to each instance at test time.

    .venv/bin/python -m recipes.accumulation.recipe --out /tmp/acc

This follows the outer loop of Harness². With no outer Y or candidate comparison,
the effect of the library on the inner loop remains unverified.
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from statistics import mean

from recurva import (
    Candidate,
    Commit,
    Controls,
    EvaluationRecord,
    Experiment,
    InnerLayer,
    LayerDefinition,
    MethodBase,
    NestingPolicy,
    primary_metric,
    retain_none,
)

# Replace with an ordered stream of benchmark tasks from one domain.
STREAM = {
    "t1": [5, 1, 4, 2, 3],
    "t2": [9, 3, 7, 1, 8, 2, 6, 4, 5, 0],
    "t3": [6, 5, 4, 3, 2, 1, 0],
}


def bubble(values: list[int], passes: int) -> list[int]:
    out = list(values)
    for _ in range(passes):
        for i in range(len(out) - 1):
            if out[i] > out[i + 1]:
                out[i], out[i + 1] = out[i + 1], out[i]
    return out


def inversions(values: list[int]) -> int:
    return sum(a > b for i, a in enumerate(values) for b in values[i + 1 :])


# ---------------------------------------------------------------------------
# Inner loop. Adapt to one instance using the library for reference.


class Solve:
    async def execute(self, cand, ctx):
        instance = STREAM[ctx.params["task"]]
        passes = int(ctx.read_json(cand.targets["strategy"])["passes"])
        out = bubble(instance, passes)
        grade = sum(a == b for a, b in zip(out, sorted(instance), strict=True)) / len(instance)
        return {"output": out, "grade": grade}


class Evidence:
    async def evaluate(self, cand, ctx):
        ex = await ctx.execution()
        return EvaluationRecord(metrics={"delivered": 1.0}, diagnostics={"output": ex["output"]})


class Grade:
    async def evaluate(self, cand, ctx):
        ex = await ctx.execution()
        return EvaluationRecord(metrics={"grade": ex["grade"]})


class AdaptWithLibrary(MethodBase):
    """Use prior lessons to pick a starting point, try variants, then adopt one and log a lesson."""

    async def step(self, ctx):
        instance = STREAM[ctx.params["task"]]
        library = ctx.read_json(ctx.targets.base("library"))
        cands = {c.id: c for c in ctx.candidates()}
        views = {v.candidate_id: v for v in ctx.feedback.views()}
        for view in views.values():
            if view.failed:
                raise RuntimeError(f"Missing evidence for {view.candidate_id}, see eval.failed")

        def passes(cid: str) -> int:
            return int(ctx.read_json(cands[cid].targets["strategy"])["passes"])

        if ctx.step == 1:
            # Scale the mean of all prior pass rates to this instance.
            rates = [lesson["passes_per_item"] for lesson in library["lessons"]]
            start = max(1, round(mean(rates) * len(instance))) if rates else 1
            return Commit([Candidate({"strategy": ctx.put_json({"passes": start})}, name="base")])
        if ctx.step == 2:
            base = passes(next(iter(cands)))
            return Commit(
                [
                    Candidate({"strategy": ctx.put_json({"passes": n})}, name=role)
                    for role, n in (("plus1", base + 1), ("larger", max(base + 2, base * 2)))
                ]
            )
        adopted = min(
            views,
            key=lambda c: (
                inversions(views[c].payload["evidence"]["diagnostics"]["output"]),
                passes(c),
            ),
        )
        n = passes(adopted)
        ctx.outputs.update(
            {
                "adopted": cands[adopted].name,
                # Distill a reusable lesson from the evidence, as in Harness² EXPERIENCE.md.
                "lesson": {
                    "cue": "sorting by adjacent swaps",
                    "passes_per_item": round(n / len(instance), 3),
                },
            }
        )
        return Commit([], stop=True, summary={"adopted": cands[adopted].name})


def task_layer() -> LayerDefinition:
    return LayerDefinition(
        name="task",
        targets={"strategy": {"passes": 1}, "library": {"lessons": []}},
        method=AdaptWithLibrary,
        execute=Solve(),
        x={"evidence": Evidence()},
        y={"grade": Grade()},  # Sealed score on the same instance.
        objective_y=primary_metric("grade"),
        retention=retain_none,
        controls=Controls(max_steps=3),
        mutation_boundary={"library": lambda base, new: None if base == new else "read-only"},
    )


# ---------------------------------------------------------------------------
# Outer loop. Accumulate lessons without an outer Y suite.


class Episode:
    """Trusted evaluator that runs the inner loop on the next task with this library."""

    async def evaluate(self, cand, ctx):
        task = cand.metadata["task"]
        child = await ctx.children.run(
            "task", targets={"library": cand.targets["library"]}, params={"task": task}, label=task
        )
        if child["status"] not in ("completed", "stopped"):
            raise RuntimeError(f"Task {task} {child['status']}: {child['error']}")
        out = child["outputs"]
        return EvaluationRecord(
            metrics={"lessons_written": 1.0 if out.get("lesson") else 0.0},
            diagnostics={"task": task, "adopted": out["adopted"], "lesson": out.get("lesson")},
        )


class Accumulate(MethodBase):
    """Merge lessons from completed tasks and submit the library for the next task."""

    def _lessons(self, ctx):
        lessons = list(ctx.read_json(ctx.targets.base("library"))["lessons"])
        for view in ctx.views():
            if view.failed:
                raise RuntimeError(f"Episode failed for {view.candidate_id}, see eval.failed")
            lesson = view.payload["episode"]["diagnostics"].get("lesson")
            if lesson:
                lessons.append(lesson)
        return lessons

    async def step(self, ctx):
        lessons = self._lessons(ctx)
        task = list(STREAM)[ctx.step - 1]
        ctx.metric("library/lessons", len(lessons))  # Track library size.
        snap = ctx.put_json({"lessons": lessons})
        # Keep the main candidate name stable and store the task ID in metadata.
        return Commit([Candidate({"library": snap}, name="library", metadata={"task": task})])

    async def finalize(self, ctx):
        # The last episode finishes after its input library has been committed.
        ctx.outputs["library"] = ctx.put_json({"lessons": self._lessons(ctx)})


def definitions() -> LayerDefinition:
    return LayerDefinition(
        name="stream",
        goal="Accumulate reusable lessons over a task stream.",
        targets={"library": {"lessons": []}},
        method=Accumulate,
        x={"episode": Episode()},
        # Without Y, the effect of the library remains unverified.
        controls=Controls(max_steps=len(STREAM), eval_concurrency=1),
        inner={
            "task": InnerLayer(
                task_layer(),
                # The parent can see status, outputs and cost. Child Y stays sealed.
                NestingPolicy(observe=frozenset({"status", "outputs", "cost"})),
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
    for cid, recs in result.x.items():
        d = recs["episode"].diagnostics
        print(cid, d["task"], "adopted", d["adopted"], "lesson", d["lesson"])


if __name__ == "__main__":
    main()
