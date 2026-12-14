---
name: rsi-implement
description: Node 3 of the Recurva SOP. Implement the Method, the Evaluators and an optional Executor against the runtime protocols, keeping Y sealed from the Method.
---

# Implement

Three protocols. The runtime calls them; it does not constrain what they do
inside.

```python
class Method(Protocol):
    async def step(self, ctx: StepContext) -> Commit | Abort: ...

class Evaluator(Protocol):
    async def evaluate(self, candidate: CommittedCandidate, ctx: EvalContext) -> EvaluationRecord: ...

class Executor(Protocol):
    async def execute(self, candidate: CommittedCandidate, ctx: EvalContext) -> Any: ...
```

Subclass `MethodBase` to get `initialize`, `finalize`, `state` and `load_state`
for free; only `step` is required.

## The Method

```python
class Climb(MethodBase):
    async def initialize(self, ctx: RunContext) -> None:
        self.base = ctx.read_json(ctx.targets.base("x"))

    async def step(self, ctx: StepContext) -> Commit:
        views = ctx.feedback.views()                  # released X only, oldest first
        x = views[-1].payload["calib"]["diagnostics"]["x"] + 1 if views else self.base
        return Commit([Candidate({"x": ctx.put_json(x)}, name="up", main=True)])
```

What a Method may read, and nothing else:

- `ctx.targets.base(name)` / `.all_base()` / `.names()` — the starting targets
- `ctx.feedback.views()`, `.for_candidate(id)`, `await .wait([ids])`
- `ctx.params`, `ctx.candidates()`, `ctx.step`, `ctx.remaining_budget()`
- `ctx.children.run(name, targets=, params=, label=)` and `.gather(...)`
- storage: `put_json`, `read_json`, `put_tree`, `read_tree`, `read_tree_text`,
  `materialize`
- models: `await ctx.chat(...)`, or `ctx.sync_model()` from a worker thread
- bookkeeping: `ctx.log`, `ctx.metric`, `ctx.usage`, `ctx.heartbeat`,
  `ctx.checkpoint.save(state)`

Return `Commit(candidates, stop=False, summary={})`, or `Abort(reason,
stop=False)` for a step that produced nothing.

**Name your candidates by role, not by value.** `name="inv1"`, not
`name="step_size=0.3"`. Names are the curve identity in TensorBoard, so they
must be stable across steps; put the value in `metadata`. Mark one candidate
`main=True` per commit to get a main curve.

## The Evaluators

```python
class Score:
    async def evaluate(self, cand, ctx: EvalContext) -> EvaluationRecord:
        x = ctx.read_json(cand.targets["x"])
        return EvaluationRecord(
            metrics={"score": -abs(x - 5)},     # the metric vector; may be empty
            cases=[...],                        # per-case results
            diagnostics={"x": x},               # trajectories, rendered output, reasons
            artifacts={},                       # snapshots
        )
```

The same class usually serves as both X and Y over different data — that is how
`single_layer_search` does it. The runtime, not the class, decides which role
an instance plays; `ctx.role` is `"x"` or `"y"` and is never shown to the Method.

An X record is projected through `feedback` before the Method sees it. A Y
record is sealed whole.

## The Executor

Use one when a single expensive execution should feed both X and Y — an agent
rollout that produces both a trajectory and a gradable artifact:

```python
layer = LayerDefinition(..., execute=Rollout(), x={...}, y={...})

class Judge:
    async def evaluate(self, cand, ctx):
        result = await ctx.execution()      # the shared execution, stored sealed
        return EvaluationRecord(metrics={"reward": grade(result)})
```

Each candidate executes once; both suites read the same result and disclose
only their own part.

## Keeping Y sealed

The runtime does not enforce this. It gives the Method a context that has no
path to Y, and that is all. You can still defeat it:

- an Evaluator that writes a score into a file the Method later reads
- an X suite whose `diagnostics` carry the grade, combined with `feedback_full`
- a `Candidate.metadata` field populated from a Y record
- a parent whose `observe` includes `"y"` passing it down into the child's params

Before leaving this node, grep the Method for every read, and for each one say
where that data came from. This is cheaper than discovering the leak in node 7.

## Async, threads and usage

`step`, `evaluate` and `execute` are coroutines on the event loop. For a
synchronous agent loop in a worker thread, use `ctx.sync_model()`; it charges
and budget-checks every call as it happens. Report non-model costs yourself
with `ctx.usage({"evaluations": 1}, source="judge")`; inside a Y evaluator
usage is sealed by default.

## Gate

The Method reads only `ctx.feedback.views()`, `ctx.targets` and `ctx.params`.
Show the grep. Then run `make check` — ruff, ruff format, mypy and pytest in
one command.
