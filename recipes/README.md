# Recipes for recursive self-improvement

Each recipe focuses on one design choice you can reuse across benchmarks.
It includes a deterministic task, a runnable implementation, and notes on
when to use the pattern and what can go wrong. Each guide explains what each
layer optimizes, how its method proposes candidates, who can see the feedback
and evaluation, and what evidence would support a claim of improvement.

The [examples](../examples/) combine these patterns in complete benchmark
experiments. For example, [Harness² on WorkBuddy-Bench Office](../examples/harness2/)
combines test-time adaptation with an experience library.

Run a recipe from the repository root with a fresh output directory. All four
run in seconds without a model or Docker. A failed, cancelled or budget-exhausted
run exits with a nonzero status. Check `eval.failed` and `run.error` in
`events.jsonl` for details.

```bash
.venv/bin/python -m recipes.single_layer_search.recipe --out /tmp/r1
.venv/bin/python -m recurva.report /tmp/r1
```

## Does a layer with X and Y need a parent?

No. **X** gives the layer's method visible calibration feedback. **Y** records
an evaluation that stays sealed from that method. A developer, a retention
policy, or an authorized parent evaluator can use Y.

| Who uses Y | When | How to configure it |
|---|---|---|
| Developer and retention policy | The root layer has no parent. | Set `y=`, `objective_y=`, and `retention=` on the layer. Inspect Y in the report or event log. |
| Trusted parent evaluator | The parent evaluates its own candidate by running a child on a set of tasks. | Set `NestingPolicy(observe=frozenset({"status", "retained", "y"}))`. The evaluator reads the child result from `ctx.children.run(...)`. |
| Child retention policy | The parent needs selected IDs and the top candidate's targets while scores stay sealed. | Configure `retention=` on the child and grant the parent only `observe={"retained"}`. |

Access to child Y does not automatically define the parent's X or Y. To test
whether a change to the improvement method transfers, give the parent its own
Y suite, sealed from its method. [Meta-optimization](meta_optimization/) does
this by evaluating the child process on held-out tasks.

### Metrics and feedback

An X or Y evaluator returns an `EvaluationRecord`. Both types of record have
the same structure.

```text
EvaluationRecord
  ├─ metrics       Numeric measurements, possibly empty
  ├─ cases         Per-case results
  ├─ diagnostics   Trajectories, rendered outputs, explanations
  └─ artifacts     Snapshots
```

- **X** passes through the feedback policy. The method reads the resulting
  views via `ctx.feedback.views()`.
- **Y** stays hidden from the method. Developers can inspect the full record.
  Retention receives candidate identities and scalar objectives. An authorized
  parent with `observe={"y"}` receives per-suite metrics and `objective_y`.
  Cases, diagnostics and artifacts stay out of that projection.
- **X can provide evidence without a score.** For example, the inner method
  in Harness² uses trajectories and deliverables. Its X metrics can be empty
  or limited to process statistics.
- **Objectives** reduce evaluation records to a single value for plotting or
  comparing candidates. Set `objective_x` if you need a scalar X score.
  Recurva requires `objective_y` whenever you define a Y suite, even with
  `retain_none`.

## Compare the patterns

| Recipe | Layers | Visible feedback (X) | Sealed evaluation (Y) | Who uses Y | What you can test |
|---|---:|---|---|---|---|
| [Single-layer search](single_layer_search/) | 1 | Training score and individual errors | Held-out case score | Developer and `retain_best` | Improvement on held-out cases |
| [Test-time adaptation](test_time_adaptation/) | 1 | Output and trace from one instance | Grade on that same instance | Developer only, with `retain_none` | Improvement on that instance |
| [Accumulation](accumulation/) | 2 | The outer layer receives the adopted candidate and lesson | No outer Y | None at the outer layer | Library growth. Its effect on performance remains unverified. |
| [Meta-optimization](meta_optimization/) | 2 | Outer X aggregates child Y on training tasks | Outer Y measures the same settings on held-out tasks | Developer and outer `retain_complete` | How strategies compare on validation tasks |

When Y selects the winner, it serves as validation. Compare the winner and
baseline on fresh test data before claiming a general improvement.

The original Harness² design pairs an inner adaptation loop with an outer
accumulation loop. The [Office variants](../examples/harness2/README.md#choose-a-variant)
add validation and a rule for admitting lessons. To compare competing outer
strategies with independent X and Y at both layers, use meta-optimization.

## Choose a pattern

1. **Do you need evidence of transfer?** Use held-out cases for single-layer
   search or held-out tasks for meta-optimization. For a single instance,
   start with test-time adaptation.
2. **What does the parent do?** Use accumulation to store lessons for future
   tasks. Use meta-optimization to evaluate alternative improvement strategies.
3. **Can one execution supply both X and Y?** If a rollout produces both a
   trajectory and a grade, share it through `LayerDefinition(execute=...)`.
   Test-time adaptation shows how to avoid running each candidate twice.
4. **Should scores affect selection?** For score-blind selection, keep grades
   out of X and set `retention=retain_none`. Y is still computed and sealed.
   The method can choose from the visible evidence, as in Harness².

## Metrics and curves

All metrics come from the event log. For a quick inspection, run
`python -m recurva.report <exp> --csv metrics.csv --html report.html`.
To export curves, install the `recurva[tensorboard]` extra. The development
bootstrap already includes it.

```bash
.venv/bin/python -m recurva.tensorboard /tmp/r1            # Export once
.venv/bin/python -m recurva.tensorboard /tmp/r1 --follow   # Append while the run is active
.venv/bin/tensorboard --logdir /tmp/r1/tensorboard
```

### TensorBoard layout

Layer level `L` starts at 0 for the innermost layer and increases outward.
Each `LayerRun` has a TensorBoard run directory under `layer_L/`. The directory
name combines the run ID and its label, when present. Tags also start with
`layer_L/`, so you can overlay runs at the same level and compare them by step.

```text
layer_1/domain-1/                 Outer run
layer_0/task-2_t1/                Inner run for task t1
  layer_0/metrics_x/<suite>/<metric>/<candidate>
  layer_0/metrics_x/<suite>/<metric>/main
  layer_0/metrics_y/...
  layer_0/objective_x/<candidate>
  layer_0/objective_y/...
  layer_0/basics/...
  layer_0/usage_cumulative/<dimension>
  layer_0/usage_subtree_cumulative/<dimension>
  layer_0/custom/<name>
  layer_0/custom_sealed/<name>
```

**Multiple candidates.** Each candidate name gets a curve. Use stable roles
such as `inv1`, `lower`, and `upper` across steps. Store changing values in
`metadata`. Unnamed candidates use their position in the commit (`c0`, `c1`, …).

**Main candidate.** Set `Candidate(..., main=True)` to also record a candidate's
metrics on the `main` curve. A commit with a single candidate marks it as
main by default. Each commit can have at most one main candidate.

### Automatic metrics

| Tag under `layer_L/` | Meaning |
|---|---|
| `metrics_x/<suite>/<metric>/<candidate>` and `.../main` | X measurements |
| `metrics_y/<suite>/<metric>/<candidate>` and `.../main` | Sealed Y measurements in the developer view |
| `objective_x/...`, `objective_y/...` | Layer objectives, when configured |
| `basics/step_seconds` | Time spent on each method step |
| `basics/candidates` | Candidates submitted per step |
| `basics/input_tokens`, `output_tokens`, `cost_usd`, `model_calls` | Usage attributed to each step, including candidate evaluations. Each tag uses the `basics/` prefix. |
| `basics/child_runs` | New child start attempts per step, including attempts blocked by a budget |
| `basics/evaluations` | Evaluations per step |
| `usage_cumulative/*` | Local usage by event sequence |
| `usage_subtree_cumulative/*` | Usage including descendants by event sequence |

### Custom metrics

Call `ctx.metric(name, value)` in a method or evaluator.

```python
ctx.metric("search/step_size", self.step_size)  # Use the current step
ctx.metric("harness/inv1/always_on_chars", n)   # Group tags with slashes
```

Methods default to the current step. Evaluators default to the step that
submitted the candidate. Override either with `step=...`. Metrics go to
`layer_L/custom/<name>`. Recurva automatically seals metrics from Y evaluators
and exports them under `layer_L/custom_sealed/<name>`.

For measurements that vary by candidate, return a metric in the evaluator's
`EvaluationRecord`. Meta-optimization uses this for `inner_delivered_y_spread`
so each candidate has its own curve and CSV rows.

## Recipe conventions

- Each `recipe.py` exposes `definitions(...) -> LayerDefinition` and a `main()`
  entry point with an `--out` argument.
- [The recipe tests](tests/test_recipes.py) run all four patterns. They check,
  for example, that test-time adaptation returns `retained=[]` and that
  accumulation has no outer Y.
- Look for `# Replace` in the source when adapting the deterministic tasks.
  Supply your own task data, evaluators, and method as needed.
- Run `python -m recurva.report <out>` to inspect the run tree and usage.
  An asterisk marks sealed Y in the developer view. Run
  `python -m recurva.tensorboard <out>` to export curves.
