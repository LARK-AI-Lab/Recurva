# Writing a Method

Your algorithm. The runtime calls it; what happens inside is yours.

```python
class Method(Protocol):
    async def step(self, ctx: StepContext) -> Commit | Abort: ...
```

Subclass `MethodBase` to get `initialize`, `finalize`, `state` and `load_state`
for free. Only `step` is required.

```python
from recurva import Candidate, Commit, MethodBase


class Climb(MethodBase):
    async def initialize(self, ctx) -> None:
        self.base = ctx.read_json(ctx.targets.base("x"))

    async def step(self, ctx) -> Commit:
        views = [v for v in ctx.feedback.views() if not v.failed]
        x = views[-1].payload["calib"]["diagnostics"]["x"] + 1 if views else self.base
        return Commit([Candidate({"x": ctx.put_json(x)}, name="up", main=True)])
```

## What a Method may read

Use the public context for inputs, including the following operations.

- `ctx.targets.base(name)`, `.all_base()`, `.names()`
- `ctx.feedback.views()`, `.for_candidate(id)`, `await .wait([ids])`
- `ctx.params`, `ctx.outputs`, `ctx.candidates()`, `ctx.step`, `ctx.remaining_budget()`
- `ctx.children.run(...)` / `.gather(...)` — see [Nested layers](nested-layers.md)
- storage: `put_json`, `read_json`, `put_tree`, `read_tree`, `read_tree_text`,
  `materialize`
- models: `await ctx.chat(...)`, `ctx.sync_model()`
- bookkeeping: `ctx.log`, `ctx.metric`, `ctx.usage`, `ctx.heartbeat`,
  `ctx.checkpoint.save(state)`

The context withholds this layer's Y records. Budget balances include sealed
usage. Avoid conditioning proposals on balances that reveal score-dependent
costs. Check the provenance of every artifact, parameter and child output.

## Feedback views

A view is one candidate's X, after the feedback policy projected it:

```python
for v in ctx.feedback.views():
    v.candidate_id     # which candidate
    v.step             # which step it came from
    v.payload          # the projection — shape depends on the feedback policy
    v.failed           # True if that evaluation raised
```

**Always handle `failed`.** An evaluator that raises still produces a view, and
a Method that assumes success will crash the run.

With `await_x=True` (the default) the views for step *n−1* are there when step
*n* starts. To await specific candidates explicitly, use
`await ctx.feedback.wait([cand_id, ...])`.

## Naming candidates

```python
Commit([
    Candidate({"p": a}, name="invariant", metadata={"temp": 0.2}),
    Candidate({"p": b}, name="domain", metadata={"temp": 0.9}, main=True),
])
```

Names are the **curve identity** in TensorBoard, so they must be stable across
steps. Use a role name, not a value: `name="invariant"`, never
`name="temp=0.2"` — put the value in `metadata`. Unnamed candidates default to
their position, `c0`, `c1`, ....

At most one candidate per commit may be `main=True`; its metrics are written a
second time under `main`, giving you one headline curve. A single-candidate
commit is `main` automatically.

## Stopping, aborting, state

```python
return Commit(cands, stop=True)              # this commit, then stop
return Abort("no proposal survived validation", stop=False)   # produced nothing
```

`state()` and `load_state()` let the runtime carry your Method across a resume.
If your Method holds anything it cannot recompute from the log, implement them:

```python
def state(self):            return {"temperature": self.t}
def load_state(self, s):    self.t = s["temperature"]
```

## Keeping Y out

The runtime hands you a context with no route to Y. It cannot stop you from
building one. The leaks we have actually seen:

- an X suite whose `diagnostics` carry the grade, combined with `feedback_full`
- an evaluator writing a score to a file the Method later reads
- `Candidate.metadata` populated from a Y record
- a parent with `observe={"y"}` passing the child's score down through `params`

Before you call a Method finished, grep it for every read and say where that
data came from. This is far cheaper than discovering the leak after the run.

## Next

- [Writing Evaluators](evaluators.md)
- [Feedback, objectives and retention](feedback-and-retention.md)
