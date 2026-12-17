---
name: 04-smoke-run
description: Use when testing a Recurva run offline or diagnosing its events, costs or resume behavior.
---

# Smoke run

The point is to find plumbing bugs while they are free. Deterministic
evaluators, `FakeProvider`, a handful of steps.

## Run it

Use a fresh directory with your toy layer and register every model it uses.

```python
from recurva import FakeProvider, run

fake = FakeProvider(lambda messages, kwargs: "a canned reply")
result = run(layer, "runs/smoke", models={"default": fake})
assert result.status in {"completed", "stopped"}
```

## Inspect the run tree and log

```bash
python -m recurva.report runs/smoke
```

Use [Observability](../../docs/source_en/guides/observability.md) for event
inspection and optional TensorBoard export.

- Match child `run.started` events, labels and candidate names to the schedule.
  A budget can block a start after the parent records its `child_runs` charge.
- `n` counts candidates with numeric objectives. `X(-)` is normal without
  `objective_x`. Check `eval:x:<suite>` and `eval:y:<suite>*` usage and match
  `eval.started`, `eval.finished` and `eval.failed` by candidate, role and suite.
- Inspect `feedback.released` for accidental score disclosures and check Y
  coverage separately. A completed run can have missing evaluations.
- For empty retention, check status, policy, Y configuration and comparable
  scores. The default policy receives no baseline.
- Verify each charge's source and sealing flag and reconcile subtree totals.

## Test resume

Follow the [deterministic resume test](../../docs/source_en/guides/resume.md)
using two fresh directories, separate from `runs/smoke`. Interrupt inside a
known evaluator and assert `cancelled`, `interrupted` and then `run.resumed`.
Recreate the same model registry, parameters and cleanup hooks. Compare
candidate snapshots, objectives, outputs, work counts and costs with the
uninterrupted control. Account for any extra charged attempts.

Expect `child.reused` only when the same call is replayed. Check that completed
steps keep their child charges even if the call never repeats. The repository's
[resume tests](../../tests/test_resume.py) also cover nested runs.

## Failure paths

Force one X exception and confirm the Method handles a failed view. Then
fail a Y suite and check for missing grades independently. A Y failure alone
does not mark an X view failed.

## Gate

The run tree is the shape you intended; every charge is attributed to the
source you expect, with Y charges marked sealed; a resumed run reuses finished
work. Record the toy-scale numbers somewhere — node 5 compares against them.
