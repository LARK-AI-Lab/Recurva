# single_layer_search

The most basic RSI building block: **one layer**. The Method proposes
candidates from X feedback, Y measures validation accuracy, and retention keeps
the best by Y.

```bash
python -m recipes.single_layer_search.recipe --out runs/sls
```

Toy task: find the threshold of a one-dimensional classifier.
`targets = {"policy": {"threshold": t}}`.

## The shape

| | |
|---|---|
| **targets** | the artifact being searched — here one number |
| **X** | accuracy and per-case results on *training* cases |
| **Y** | accuracy on *held-out* cases, sealed from the Method |
| **retention** | `retain_best` — keep the best Y |
| **Claim** | compare candidates on validation cases |

Run this from the source checkout. Only the training suite shows individual errors.

```python
from recipes.single_layer_search.recipe import Accuracy, CoordinateSearch, make_cases
from recurva import Controls, LayerDefinition, primary_metric

layer = LayerDefinition(
    name="search",
    targets={"policy": {"threshold": 50.0}},
    method=CoordinateSearch,
    x={"train": Accuracy(make_cases(1, 60), per_case=True)},
    y={"heldout": Accuracy(make_cases(2, 60), per_case=False)},
    objective_x=primary_metric("accuracy"),
    objective_y=primary_metric("accuracy"),
    controls=Controls(max_steps=6),
)
```

The first step includes the starting threshold as `center`. Since Y selects a
winner, compare it with that baseline on independent test tasks before claiming
a general improvement.

## When to use it

Whenever you are searching for a better artifact and want to claim the result
generalizes: prompt search, hyper-parameter search, policy tuning. It is also
the inner building block of larger designs.

## What to watch

- **Overfitting to X is visible.** If the X curve keeps improving while Y
  flattens or declines, the search is fitting the training cases. That
  divergence is the whole reason Y exists.
- `retain_best` keeps the best Y candidate, not the last one. The Method's
  final proposal is not automatically its best.
- Y noise sets your resolution. Measure it before trusting a small gain —
  see [designing an experiment](../development/workflow.md).

## Next

- [test-time adaptation](test-time-adaptation.md) — when there is no held-out set
- [meta-optimization](meta-optimization.md) — searching over *how* to search
