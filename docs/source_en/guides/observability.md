# Observability

Everything comes from `events.jsonl`. The report, the curves and resume are all
renderings of that one append-only log — nothing else is authoritative.

## The report

```bash
.venv/bin/python -m recurva.report runs/tune
```

```text
outer-1 <root> completed steps=3 0.0s X(best=-2 n=3) Y*(-) retained=[] evaluations=27 child_runs=3
  inner-2 [step=1] <trusted-evaluation> completed steps=4 0.0s X(best=-13 n=4) Y*(best=-14 n=4) retained=['inner-2/s4/c0']
  inner-3 [step=2] <trusted-evaluation> completed steps=4 0.0s X(best=-9 n=4) Y*(best=-10 n=4) retained=['inner-3/s4/c0']
(* = sealed Y, developer view)
usage by source:
  child:inner: child_runs=3
  eval:x:calib: evaluations=12
  eval:y:heldout*: evaluations=12
  step: steps=15
framework overhead: 0.005s store + 0.0s ledger of 0.008s wall
```

What to read:

| Part | Tells you |
|---|---|
| the tree | run shape, labels, kinds — a child count twice what you expected is a scheduling bug |
| `X(...)` / `Y*(...)` | best objective and number of evaluations; `n=0` means the suite never ran |
| `retained=[]` | with `retain_best`, nothing beat the baseline — check that is what you meant |
| `usage by source` | `eval:x:<suite>`, `eval:y:<suite>` (sealed, `*`), `child:<layer>`, `step`. **A charge under the wrong source is a sealing bug, not a reporting bug** |
| `framework overhead` | high at toy scale is meaningless; high at real scale means the store or ledger is a bottleneck |

Other output formats:

```bash
... -m recurva.report runs/tune --csv metrics.csv --html report.html
... -m recurva.report runs/tune --json
... -m recurva.report runs/tune --price input_tokens=0.3,output_tokens=1.2
```

`--price` is USD per million tokens. The report is a **developer** view: sealed
records are included and marked.

## Curves in TensorBoard

```bash
.venv/bin/python -m recurva.tensorboard runs/tune
.venv/bin/python -m recurva.tensorboard runs/tune --follow
.venv/bin/tensorboard --logdir runs/tune/tensorboard
```

`--follow` appends as the log grows, so curves update during a run. Needs the
`tensorboard` extra.

Tags are grouped by layer, `layer_0` innermost, so curves from the same depth
stack on one chart:

```text
layer_L/metrics_x/<suite>/<metric>/<candidate>   one curve per candidate name
layer_L/metrics_x/<suite>/<metric>/main          the main candidate
layer_L/metrics_y/...                            sealed, developer view
layer_L/objective_x/..., objective_y/...
layer_L/basics/step_seconds|candidates|input_tokens|output_tokens|cost_usd|model_calls|child_runs|evaluations
layer_L/usage_cumulative/<dim>
layer_L/custom/<name>, layer_L/custom_sealed/<name>
```

All of `basics/*` is recorded for you. Watch `usage_cumulative/*` against your
budget during a long run.

### Your own metrics

```python
ctx.metric("search/step_size", self.step_size)   # "/" groups in the UI
ctx.metric("harness/inv1/chars", n)
```

The step defaults sensibly: the current step in a Method, the evaluated
candidate\'s step in an Evaluator. Metrics written in a Y evaluator are marked
sealed and exported under `custom_sealed/`.

```{tip}
Candidate **names** are the curve identity, so keep them stable across steps.
Unstable names show up as a fan of single-point curves.
```

## Reading the log directly

```bash
python3 -c "
import json
for e in map(json.loads, open('runs/tune/events.jsonl')):
    print(e['seq'], e['type'], e.get('run',''), e.get('candidate',''))
" | head -40
```

Useful types: `run.started`, `step.started`, `step.committed`,
`feedback.released`, `eval.failed`, `retention`, `child.reused`,
`run.finished`. When a Method behaved oddly, read `feedback.released` — it is
exactly what the Method was given.

## Generate reports, do not transcribe them

For anything you intend to publish, write a script that reads the run
directories and emits the prose, tables and figures, so re-running it
reproduces every number.

## Next

- [The development workflow](../development/workflow.md) — where this fits in
  the procedure
