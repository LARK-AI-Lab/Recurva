# test_time_adaptation

Improve repeatedly **on one instance**. Run a base, propose variants, run each
once, and let the Method pick from **execution evidence alone**. Scores are
computed at execution time but sealed from the Method.

```bash
python -m recipes.test_time_adaptation.recipe --out runs/tta
```

This is the skeleton of the Harness² inner layer — per-task Propose–Probe–Compose.

## The shape

| | |
|---|---|
| **targets** | the artifact being adapted for this instance |
| **X** | execution evidence — output, trajectory. **No scores** |
| **Y** | the grade of the same instance, sealed |
| **retention** | `retain_none` — the Method's own choice stands |
| **Claim** | performance on the current instance |

Two features of the runtime carry this pattern:

**One execution, two disclosures.** `LayerDefinition(execute=...)` runs each
candidate once; the X suite discloses the trajectory and the Y suite the grade,
from the same result. See [Evaluators and Executors](../guides/evaluators.md).

**Score-blind selection.** `retain_none` means Y is measured and sealed but
never overrides the algorithm. The Method selects from evidence, which is
exactly the regime Harness² operates in.

## When to use it

When there is no held-out set to speak of — the task *is* the instance — and
you want the agent to improve its own approach while working. Test-time
compute, self-refinement, iterative repair.

## What to watch

```{warning}
Same-task Y measures performance on the current task. To assess
generalization, evaluate on separate tasks that did not guide selection.
```

- With a small budget there may be only one final candidate, which makes
  "selection" trivial. Check the arithmetic before building selection
  machinery you cannot exercise.
- X records a `delivered` flag and supplies the output and trace. The Method
  chooses by counting inversions in the output. Compare its choice with the
  per-candidate grades printed by the recipe.

## Next

- [accumulation](accumulation.md) — carrying what was learned to the next task
