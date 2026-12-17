# Observability

Everything comes from `events.jsonl`. The report, the curves and resume are all
renderings of that one append-only log — nothing else is authoritative.

## The report

```bash
python -m recipes.accumulation.recipe --out runs/stream
python -m recurva.report runs/stream
```

Example output from the repository recipe (timings vary).

```text
stream-1 <root> completed steps=3 0.0s X(-) Y*(-) retained=[] evaluations=21 child_runs=3
  task-2 [t1] <trusted-evaluation> stopped steps=3 0.0s X(-) Y*(best=1 n=3) retained=[] evaluations=6
  task-3 [t2] <trusted-evaluation> stopped steps=3 0.0s X(-) Y*(best=0.8 n=3) retained=[] evaluations=6
  task-4 [t3] <trusted-evaluation> stopped steps=3 0.0s X(-) Y*(best=1 n=3) retained=[] evaluations=6
(* = sealed Y, developer view)
usage by source:
  child:task: child_runs=3
  eval:x:episode: evaluations=3
  eval:x:evidence: evaluations=9
  eval:y:grade*: evaluations=9
  step: steps=12
framework overhead: 0.007s store + 0.0s ledger of 0.01s wall (74.1932%)
```

What to read:

| Part | Tells you |
|---|---|
| the tree | run shape, labels and kinds. Compare actual child starts with `child_runs`, which includes attempts blocked by a budget |
| `X(...)` / `Y*(...)` | best objective and count of candidates with numeric objectives. A dash means no numeric objectives, even if suites ran |
| `retained=[]` | check policy, status, Y configuration and missing scores. The runtime supplies no baseline |
| `usage by source` | `eval:x:<suite>`, `eval:y:<suite>` (sealed, `*`), `child:<layer>`, `step`. **A charge under the wrong source is a sealing bug, not a reporting bug** |
| `framework overhead` | high at toy scale is meaningless; high at real scale means the store or ledger is a bottleneck |

For coverage, match `eval.started`, `eval.finished` and `eval.failed` by
candidate, role and suite. A missing Y score does not mark X feedback failed.
CSV gives metric points and JSON gives run summaries. For paired comparisons,
save task and repeat identifiers in `EvaluationRecord.cases` and read them
from `eval.finished` events.

```bash
python -m recurva.report runs/stream --csv metrics.csv --html report.html
python -m recurva.report runs/stream --json
python -m recurva.report runs/stream --price input_tokens=0.3,output_tokens=1.2
```

`--price` is USD per million tokens. The report is a **developer** view: sealed
records are included and marked.

## Curves in TensorBoard

```bash
python -m recurva.tensorboard runs/stream
python -m recurva.tensorboard runs/stream --follow
tensorboard --logdir runs/stream/tensorboard
```

Install the `tensorboard` extra. Choose one export command. With `--follow`
the exporter waits for the log, updates during a run and follows interruptions
through resume. Without it the experiment must already have an event log.

The default destination is `<experiment>/tensorboard`. For `--logdir`, use
a new or empty directory or an unmodified export of the same experiment.
The exporter refuses the source directory, its ancestors, links, unmarked
older exports and unrelated files. Choose a fresh path if a check fails.

Tags are grouped by layer, `layer_0` innermost, so curves from the same depth
stack on one chart:

```text
layer_L/metrics_x/<suite>/<metric>/<candidate>   one curve per candidate name
layer_L/metrics_x/<suite>/<metric>/main          the main candidate
layer_L/metrics_y/...                            sealed, developer view
layer_L/objective_x/..., objective_y/...
layer_L/basics/step_seconds|candidates|input_tokens|output_tokens|cost_usd|model_calls|child_runs|evaluations
layer_L/usage_cumulative/<dim>                   local charges
layer_L/usage_subtree_cumulative/<dim>           including descendants
layer_L/custom/<name>, layer_L/custom_sealed/<name>
```

Use the root's `usage_subtree_cumulative/*` for the whole experiment.
Both cumulative series use event sequence as the horizontal axis for
`input_tokens`, `output_tokens`, `model_calls`, `cost_usd`, `evaluations`
and `child_runs`. Other curves use Method steps. For custom budget
dimensions sum the raw `usage` events once across the relevant runs.

### Your own metrics

```python
ctx.metric("search/step_size", self.step_size)   # "/" groups in the UI
ctx.metric("harness/inv1/chars", n)
```

The step defaults sensibly: the current step in a Method, the evaluated
candidate's step in an Evaluator. Metrics written in a Y evaluator are marked
sealed and exported under `custom_sealed/`.

```{tip}
Candidate **names** are the curve identity, so keep them stable across steps.
Unstable names show up as a fan of single-point curves.
```

## Reading the log directly

The context methods `log`, `metric` and `heartbeat` preserve custom fields
that conflict with event metadata under `user_fields`. For example,
`ctx.heartbeat(seq="epoch-2")` records the label in `event["user_fields"]["seq"]`
and keeps `event["seq"]` as the journal sequence number.

```python
from itertools import islice
from recurva import Store

for e in islice(Store("runs/stream").events(), 40):
    print(e["seq"], e["type"], e.get("run", ""), e.get("candidate", ""))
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
