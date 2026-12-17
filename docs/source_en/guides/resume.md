# Interrupt and resume

A run can continue from its last committed step. Keep the event log and
the experiment's object store together.

## Interrupting

Use `exp.interrupt()` on any platform. On POSIX, `SIGINT` and `SIGTERM`
interrupt active experiments on the main thread. The runtime respects
ignored signals and restores prior handlers when the last experiment exits.
An interrupt will

1. run the shutdown hooks you registered with `exp.on_shutdown(hook)`,
2. cancel the whole run tree,
3. record each run as `cancelled` with reason `interrupted`.

The log preserves completed work. In-flight evaluations may restart.
Make external side effects idempotent and register cleanup hooks.

## Resuming

```python
exp = Experiment("runs/tune", models=models)
exp.on_shutdown(cleanup)
result = await exp.run(layer, resume=True)
```

Recreate the original model registry and shutdown hooks. Resume rebuilds
committed candidates, outputs and Method state and accounts for prior usage
across the subtree. Wall-time clocks start again. Resuming a finished
experiment returns the previous result without exercising recovery.
If the interruption happened before the first commit, the run restarts at
step one without calling `stop_when` on an empty history.

Without `resume=True`, pointing an `Experiment` at a directory that already
holds runs refuses to start:

```text
ValueError: runs/tune already holds runs; pass resume=True to continue them
```

That is deliberate — the runtime will not extend an event log it was not told
to extend, and will not silently discard one either.

## Children on resume

Child runs have **deterministic keys** built from the parent, the call kind, the
origin, the label and the layer name. On resume the key is recomputed, and:

| Child state | What happens |
|---|---|
| finished | reused when the call is replayed, producing `child.reused` without a second charge |
| interrupted | resumed itself |
| **failed** | **reused in that state — not retried** |

```{warning}
That last row surprises people. A child that ended failed stays failed across a
resume. To retry it you must change its key — a different `label` is the usual
way — or start from a fresh working copy.
```

A committed step with released feedback may never call its child again.
Expect `child.reused` only when replay reaches the same call. Keep call order
and labels stable across attempts.

## Test it before you need it

Run this offline example from the checkout. It interrupts one training
evaluation after the second step commits and compares the resumed result
with an uninterrupted run.

```python
import asyncio
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from recipes.single_layer_search.recipe import definitions
from recurva import Experiment


async def check(root):
    layer = definitions(steps=3)
    reference = await Experiment(root / "reference").run(layer)
    exp = Experiment(root / "interrupted")

    class Interrupt:
        async def evaluate(self, cand, ctx):
            if cand.step == 2 and cand.index == 0:
                exp.interrupt()
                await asyncio.sleep(0)  # let cancellation propagate
            return await layer.x["train"].evaluate(cand, ctx)

    first = await exp.run(replace(layer, x={"train": Interrupt()}))
    assert first.status == "cancelled"
    assert any(e.get("interrupted") for e in exp.store.events() if e["type"] == "run.finished")
    again = Experiment(root / "interrupted")
    resumed = await again.run(layer, resume=True)
    assert any(e["type"] == "run.resumed" for e in again.store.events())
    assert resumed.status == reference.status == "completed"
    assert resumed.candidates == reference.candidates
    assert resumed.objective_x == reference.objective_x
    assert resumed.objective_y == reference.objective_y
    assert resumed.outputs == reference.outputs and resumed.cost == reference.cost


with TemporaryDirectory() as tmp:
    asyncio.run(check(Path(tmp)))
```

This example interrupts before the evaluator incurs costs. If external work
was already charged, include those attempts in your expected ledger.

## Checkpoints

Implement `state()` and `load_state(state)` for mutable Method state that
cannot be reconstructed from feedback. Only checkpoints from committed
steps are eligible. `ctx.checkpoint.save(state)` can supply an explicit
snapshot when `state()` returns `None`. Otherwise the automatic checkpoint
at commit supersedes it. Work inside an uncommitted step can repeat.

## Next

- [Observability](observability.md) — reading what a resumed run did
- [Budgets and limits](budgets.md) — the other way a run ends early
