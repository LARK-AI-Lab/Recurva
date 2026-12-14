# Writing Evaluators and Executors

An Evaluator measures one candidate and returns a record. The runtime decides
whether that record is X or Y; the class does not know and does not need to.

```python
class Evaluator(Protocol):
    async def evaluate(self, candidate: CommittedCandidate, ctx: EvalContext) -> EvaluationRecord: ...
```

```python
from recurva import EvaluationRecord


class Accuracy:
    def __init__(self, cases):
        self.cases = cases                     # X and Y differ by data, not by class

    async def evaluate(self, cand, ctx) -> EvaluationRecord:
        threshold = ctx.read_json(cand.targets["threshold"])
        rows = [{"x": x, "ok": (x >= threshold) == label} for x, label in self.cases]
        return EvaluationRecord(
            metrics={"accuracy": sum(r["ok"] for r in rows) / len(rows)},
            cases=rows,
            diagnostics={"threshold": threshold},
        )
```

Then wire the same class into both roles with different data:

```python
x={"calib": Accuracy(train_cases)},
y={"heldout": Accuracy(holdout_cases)},
```

## The four parts of a record

| Part | For |
|---|---|
| `metrics` | the metric vector. **May be empty** — an X suite that only supplies evidence is normal |
| `cases` | per-case results, carried into feedback by `feedback_full` |
| `diagnostics` | trajectories, rendered output, reasons — the qualitative evidence |
| `artifacts` | snapshots produced by the evaluation |

An X record is projected through the feedback policy before a Method sees it.
A Y record is sealed whole.

## What an Evaluator may use

`EvalContext` is trusted — more trusted than a Method\'s context. It has the
shared storage and model helpers, plus:

- `ctx.candidate` — the candidate under evaluation
- `ctx.role` — `"x"` or `"y"`; never exposed to a Method
- `ctx.suite` — the suite name you were registered under
- `await ctx.execution()` — the shared Executor result
- `ctx.children` — run an inner layer (`trusted-evaluation`); see
  [Nested layers](nested-layers.md)

Usage reported from a Y evaluator is sealed by default:

```python
ctx.usage({"judge_calls": 1}, source="judge")     # sealed because role == "y"
```

## Executors: run once, measure twice

When one expensive execution should feed both X and Y — an agent rollout that
yields both a trajectory and a gradable artifact — declare an Executor:

```python
layer = LayerDefinition(..., execute=Rollout(), x={"trace": Trace()}, y={"grade": Grade()})


class Rollout:
    async def execute(self, cand, ctx):
        return await run_agent(ctx.read_tree_text(cand.targets["harness"]))


class Trace:                       # X: discloses the trajectory, no score
    async def evaluate(self, cand, ctx):
        r = await ctx.execution()
        return EvaluationRecord(metrics={"turns": r.turns}, diagnostics={"trace": r.trace})


class Grade:                       # Y: discloses the score, sealed
    async def evaluate(self, cand, ctx):
        r = await ctx.execution()
        return EvaluationRecord(metrics={"reward": score(r.deliverable)})
```

Each candidate executes **once**. The result is stored sealed; each suite
discloses only its own part. This is the normal shape for agent work, and it is
what [test-time adaptation](../recipes/test-time-adaptation.md) uses.

## Failure

An evaluator that raises is recorded as `eval.failed`. The candidate simply
lacks that record, and the corresponding X view is marked `failed` — the run
continues. Test this path deliberately; a Method that assumes every view
succeeded will fall over the first time an endpoint hiccups.

## Concurrency

Evaluations are scheduled as soon as a candidate is committed, bounded by
`Controls(eval_concurrency=N)`. X and Y for a candidate run concurrently, and Y
never blocks the Method.

If your evaluator drives a synchronous agent loop in a worker thread, use
`ctx.sync_model()` rather than trying to reach the event loop — every call is
still charged and budget-checked as it happens.

## Next

- [Feedback, objectives and retention](feedback-and-retention.md)
- [Budgets and limits](budgets.md)
