# Meta-optimization with independent X and Y suites

The outer loop optimizes **how the inner loop improves**. Its target might be
search hyperparameters, a proposal strategy, the improver's prompt, or an
experience library. Each outer candidate configures a fresh inner run on each
task. The outer evaluator measures what those runs deliver. Both layers have
their own visible feedback (X) and sealed evaluation (Y).

```text
LayerRun "meta" (outer, search hyperparameters)
  Step t    Read outer X → propose settings → commit
    Outer X (InnerProcessQuality on training tasks)
      ├─ LayerRun "inner" on task a → retained Y ─┐
      ├─ LayerRun "inner" on task b → retained Y ─┼─ mean → outer X → method
      └─ ...                                     ┘
    Outer Y (same evaluator on held-out tasks e and f) → mean → sealed outer Y
  Finish    retain_best selects by outer Y
```

| Component | Outer layer | Inner layer |
|---|---|---|
| Target | `meta` contains `initial_step` and `decay`. | `policy` stores `{"threshold": t}`. |
| Method | `MetaSearch` starts with a grid, then refines the best settings on X. | `InnerSearch` gets three steps with the proposed settings. |
| X | Mean delivered inner Y on training tasks. | Accuracy on training cases within one task. |
| Y | Mean delivered inner Y on held-out tasks, sealed from the outer method. | Accuracy on held-out cases within the task. |
| Who uses Y | The developer and outer `retain_best`. | The trusted outer evaluator with permission from the nesting policy, and inner `retain_best`. |
| Evidence of improvement | Compare search strategies on held-out tasks. | Compare thresholds on held-out cases. |

## Implementation notes

- **Split the tasks as well as the cases.** Settings that work on the training
  tasks can overfit. Outer Y measures performance on separate tasks.
- **Authorize the trusted evaluator.** With `observe={"status","retained","y","cost"}`,
  the evaluator can read child Y and aggregate it across training tasks.
  The outer method receives the aggregate through `ctx.feedback.views()`.
- **Define the parent suites explicitly.** Reading child Y does not automatically
  create a parent metric. Here `train_tasks` produces outer X and `heldout_tasks`
  produces outer Y. The outer method never sees the latter scores.
- **Budget for nesting.** Each outer candidate triggers one inner run per task,
  or `len(TRAIN_TASKS) + len(HELDOUT_TASKS)` runs. Set a budget on the nesting
  edge, for example `Budget({"cost_usd": Limit(50)})`.
- For a related design, use [test-time adaptation](../test_time_adaptation/)
  inside a loop that manages a Harness² library. See the
  [Office variants](../../examples/harness2/README.md#choose-a-variant).

```bash
.venv/bin/python -m recipes.meta_optimization.recipe --out /tmp/meta
.venv/bin/python -m recurva.report /tmp/meta --html /tmp/meta.html
```
