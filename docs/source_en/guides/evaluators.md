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

`EvalContext` is trusted — more trusted than a Method's context. It has the
shared storage and model helpers, plus:

- `ctx.candidate` — the candidate under evaluation
- `ctx.role` — `"x"` or `"y"` for suites, `"exec"` with `suite="execute"` for the Executor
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
from recurva import Candidate, Commit, EvaluationRecord, LayerDefinition, TreeValue, primary_metric


class Submit:
    async def step(self, ctx):
        return Commit([Candidate(ctx.targets.all_base())])


class Rollout:
    async def execute(self, cand, ctx):
        files = ctx.read_tree_text(cand.targets["harness"])
        return {"turns": 1, "trace": ["read answer"], "deliverable": files["answer.txt"]}


class Trace:
    async def evaluate(self, cand, ctx):
        r = await ctx.execution()
        return EvaluationRecord(metrics={"turns": r["turns"]}, diagnostics={"trace": r["trace"]})


class Grade:
    async def evaluate(self, cand, ctx):
        r = await ctx.execution()
        return EvaluationRecord(metrics={"reward": float(r["deliverable"] == "42")})


layer = LayerDefinition(
    name="answer", targets={"harness": TreeValue({"answer.txt": "42"})},
    method=Submit, execute=Rollout(), x={"trace": Trace()}, y={"grade": Grade()},
    objective_y=primary_metric("reward"),
)
```

Return a JSON-serializable value, which may include nested `Snapshot` references.
The first `ctx.execution()` starts the work. Both suites share the result, and
the runtime stores it sealed for resume. Audit which fields X discloses.

## Failure

An evaluator exception produces `eval.failed` and leaves the record missing.
An X failure sets `FeedbackView.failed`. A Y failure leaves X unchanged.
Check coverage by candidate, role and suite even for a completed run.
With several suites, name one explicitly in `primary_metric`. A missing
named suite or metric gives `None`.

## Concurrency

`Controls(eval_concurrency=N)` limits active (candidate, role) groups **per run**.
Suites within a group run concurrently. X and Y compete for the same slots,
so a slow Y can delay a later X even though the Method never awaits Y directly.
Use a separate shared limit for containers or model requests across runs.
For synchronous agent code in a worker thread, use `ctx.sync_model()`.

## Next

- [Feedback, objectives and retention](feedback-and-retention.md)
- [Budgets and limits](budgets.md)
