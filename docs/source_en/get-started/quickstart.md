# Quick start

A complete experiment in thirty lines. It is deliberately trivial — a number
climbing towards a target — so that nothing distracts from the shape every
Recurva experiment has.

## Before you start

From the repository root with Python 3.12+ in a virtual environment, run:

```bash
python -m pip install -e .
```

No API key or dataset is needed. See [Installation](installation.md) for
the full development setup.

## The whole thing

```python
import asyncio

from recurva import (
    Candidate, Commit, Controls, EvaluationRecord, Experiment,
    LayerDefinition, MethodBase, primary_metric,
)


class Climb(MethodBase):
    """The algorithm: read the last X feedback, propose one step up."""

    async def step(self, ctx):
        views = [v for v in ctx.feedback.views() if not v.failed]
        x = views[-1].payload["calib"]["diagnostics"]["x"] + 1 if views else 0
        return Commit([Candidate({"x": ctx.put_json(x)}, name="up", main=True)])


class Score:
    """The evaluator: how close is this candidate to 3?"""

    async def evaluate(self, cand, ctx):
        x = ctx.read_json(cand.targets["x"])
        return EvaluationRecord(metrics={"score": -abs(x - 3)}, diagnostics={"x": x})


layer = LayerDefinition(
    name="climb",
    targets={"x": 0},                  # what this layer optimizes
    method=Climb,
    x={"calib": Score()},              # the Method may see this
    y={"sealed": Score()},            # sealed from the Method
    objective_y=primary_metric("score"),
    controls=Controls(max_steps=5),
)


async def main():
    result = await Experiment("runs/climb").run(layer)
    print(result.status, result.steps, result.retained)
    print(result.objective_y)


asyncio.run(main())
```

Both suites run the same deterministic scorer. The example illustrates
API visibility with no independent holdout data.

Save as `climb.py` and run it.

```bash
python climb.py
```

```text
completed 5 ['climb-1/s4/c0']
{'climb-1/s1/c0': -3.0, 'climb-1/s2/c0': -2.0, 'climb-1/s3/c0': -1.0,
 'climb-1/s4/c0': 0.0, 'climb-1/s5/c0': -1.0}
```

## Read what happened

Look closely at that output. The Method climbed past the target: `x` reached 3
at step 4 and kept going to 4 at step 5, so the score went `-3, -2, -1, 0, -1`.
**The retained candidate is step 4's, not the last one.** Retention compares
candidates by their Y objective and keeps the best — it does not assume the
algorithm's final answer is its best answer.

Inspect the report. The excerpt omits timing overhead.

```bash
python -m recurva.report runs/climb
```

```text
climb-1 <root> completed steps=5 0.0s X(-) Y*(best=0 n=5) retained=['climb-1/s4/c0'] evaluations=10
(* = sealed Y, developer view)
usage by source:
  eval:x:calib: evaluations=5
  eval:y:sealed*: evaluations=5
  step: steps=5
```

Three things worth noticing:

- `Y*` carries an asterisk. The report is a **developer** view and shows you the
  sealed evaluation; your Method never saw any of it.
- `X(-)` is empty because we set no `objective_x`. The X suite still ran — the
  Method read its diagnostics every step — but nothing reduced it to a number.
  X does not need a score. See [Core concepts](core-concepts.md).
- Costs are attributed per source, with Y marked sealed. In a real experiment
  this is how you catch an evaluation being charged to the wrong side.

## What each piece is

| Piece | Role |
|---|---|
| `LayerDefinition` | declares what is optimized and how it is measured |
| `targets` | the artifact under optimization; here one integer, in practice a prompt or a file tree |
| `Method` | your algorithm. Returns one `Commit` of candidates per step |
| `x` suites | evaluations whose results are projected back to the Method as feedback |
| `y` suites | evaluations sealed from the Method, for retention and for you |
| `Controls` | when to stop |
| `Experiment` | runs it, writing a content-addressed store and an append-only event log |

## Where to go next

- [Core concepts](core-concepts.md) — what X and Y really mean, and why the
  separation is the point.
- [Recipes](../recipes/index.md) — four runnable algorithm patterns. Pick the
  one that matches your problem rather than starting from this toy.
- [Defining a layer](../guides/defining-a-layer.md) — every field of
  `LayerDefinition`, and the defaults that will bite you.

```{tip}
Give each experiment its own directory. Pointing `Experiment` at one that
already holds a run refuses to start rather than guessing what you meant:

    ValueError: runs/climb already holds runs; pass resume=True to continue them

That is the runtime protecting an event log it has not been told to extend.
See [Interrupt and resume](../guides/resume.md).
```
