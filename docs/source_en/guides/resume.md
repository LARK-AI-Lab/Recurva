# Interrupt and resume

Long runs get interrupted. The event log is append-only and every state change
is recorded before it is relied upon, so a run can continue from where it
stopped.

## Interrupting

`SIGINT` or `SIGTERM`, or `exp.interrupt()` from code, will:

1. run the shutdown hooks you registered with `exp.on_shutdown(hook)`,
2. cancel the whole run tree,
3. record each run as `cancelled` with reason `interrupted`.

Committed records are kept. Nothing in flight is lost from the log.

## Resuming

```python
result = await Experiment("runs/tune").run(layer, resume=True)
```

Each run continues after its **last committed step**. Your Method is
reconstructed and given back whatever `state()` returned, through
`load_state()`.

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
| finished | reused; `child.reused` is emitted and its usage restored into the parent ledger |
| interrupted | resumed itself |
| **failed** | **reused in that state — not retried** |

```{warning}
That last row surprises people. A child that ended failed stays failed across a
resume. To retry it you must change its key — a different `label` is the usual
way — or start from a fresh working copy.
```

A resume that re-runs work it should have reused means your keys are not
stable. The usual cause is a label containing a timestamp or a random value.
Check `child_runs` in the report: it should not grow on a pure resume.

## Test it before you need it

Resume is the feature people rely on most and test least. Do it at toy scale:

```python
exp = Experiment("/tmp/smoke")
task = asyncio.create_task(exp.run(layer))
await asyncio.sleep(0.2)
exp.interrupt()
await task                                     # cancelled (interrupted)

await Experiment("/tmp/smoke").run(layer, resume=True)
```

Then confirm in the report that finished children were reused. `tests/test_signal.py`
does the same end to end with a real `SIGTERM` if you want a template.

Do it once on the **real** run too, early, while discovering an unstable key is
still cheap.

## Checkpoints

`ctx.checkpoint.save(state)` records a snapshot of your Method\'s state at the
current step. The runtime also checkpoints automatically; call it explicitly
when your Method holds expensive state you would rather not recompute.

## Next

- [Observability](observability.md) — reading what a resumed run did
- [Budgets and limits](budgets.md) — the other way a run ends early
