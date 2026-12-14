---
name: rsi-smoke-run
description: Node 4 of the Recurva SOP. Run the layer at toy scale with deterministic evaluators and a fake model, then verify the run tree, cost attribution, metrics and resume before spending anything.
---

# Smoke run

The point is to find plumbing bugs while they are free. Deterministic
evaluators, `FakeProvider`, a handful of steps.

## Run it

```python
from recurva import Experiment, FakeProvider

fake = FakeProvider(lambda messages, kwargs: "a canned reply")   # respond(messages, kwargs)
exp = Experiment("/tmp/smoke", models={"default": fake})
result = await exp.run(layer)
```

Or synchronously: `run(layer, "/tmp/smoke", models={...})`.

Give the experiment its own throwaway directory each time. Pointing it at one
that already holds a run raises `ValueError: ... already holds runs; pass
resume=True to continue them` — the runtime will not extend an event log it was
not told to extend. Resume is a real behaviour you want to test on purpose,
which you do below.

## Read the run tree

```bash
.venv/bin/python -m recurva.report /tmp/smoke
```

Check four things:

**Shape.** One root per experiment, one child per intended inner call, each
labelled as you expected. A child count that is double what you planned usually
means an evaluation is being scheduled per suite rather than per candidate.

**Objectives.** `X(best=… n=…)` and `Y*(best=… n=…)` — the `*` marks sealed,
developer-view data. `n` is the number of evaluations; if it is zero, the suite
never ran.

**Retention.** `retained=[...]`. Empty with `retain_best` means no candidate
beat the baseline — check that is what you meant, not a broken objective.

**Cost attribution.** The `usage by source` block names every charge:
`eval:x:<suite>`, `eval:y:<suite>` (sealed, marked `*`), `child:<layer>`,
`step`. A charge under the wrong source is a sealing bug, not a reporting bug.

Also look at `framework overhead` — a high fraction at toy scale is normal and
means nothing; at real scale it means the store or ledger is the bottleneck.

## Read the event log

`events.jsonl` is the record; the report is only a rendering of it.

```bash
python3 -c "
import json
for e in map(json.loads, open('/tmp/smoke/events.jsonl')):
    print(e['seq'], e['type'], e.get('run',''), e.get('candidate',''))
" | head -40
```

Useful types: `run.started`, `step.started`, `step.committed`,
`feedback.released`, `eval.failed`, `retention`, `child.reused`,
`run.finished`. If the Method behaved oddly, read `feedback.released` to see
exactly what it was given.

## Check the curves

```bash
.venv/bin/python -m recurva.tensorboard /tmp/smoke
.venv/bin/tensorboard --logdir /tmp/smoke/tensorboard
```

Tags are grouped `layer_L/…` with `layer_0` innermost. One curve per candidate
name plus `main`. Unstable candidate names show up here as a fan of
single-point curves — fix the names in node 3 rather than living with it.

## Test resume

This is the check people skip, and resume is the feature they most rely on
later.

```python
exp = Experiment("/tmp/smoke")
task = asyncio.create_task(exp.run(layer))
await asyncio.sleep(0.2); exp.interrupt()
await task                                      # status: cancelled (interrupted)

result = await Experiment("/tmp/smoke").run(layer, resume=True)
```

Then confirm in the report that finished children were reused rather than
re-run — look for `child.reused` in the log, and check `child_runs` did not
grow. A resumed run that redoes work means your child keys are not stable,
usually because a label embeds a timestamp or a random value.

`tests/test_signal.py` does this end to end with a real SIGTERM if you want a
template.

## Failure paths

Make an evaluator raise, once, deliberately. You should see `eval.failed`, the
candidate missing that record, and the X view marked `failed` — not a dead run.
A Method that assumes every view succeeded will crash here, which is the point.

## Gate

The run tree is the shape you intended; every charge is attributed to the
source you expect, with Y charges marked sealed; a resumed run reuses finished
work. Record the toy-scale numbers somewhere — node 5 compares against them.
