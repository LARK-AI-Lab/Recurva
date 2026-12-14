# single_layer_search

The most basic RSI building block: **one layer**. The Method proposes
candidates from X feedback, Y verifies on held-out data, and retention keeps
the best by Y.

```bash
.venv/bin/python -m recipes.single_layer_search.recipe --out /tmp/sls
```

Toy task: find the threshold of a one-dimensional classifier.
`targets = {"threshold": t}`.

## The shape

| | |
|---|---|
| **targets** | the artifact being searched — here one number |
| **X** | accuracy and per-case results on *training* cases |
| **Y** | accuracy on *held-out* cases, sealed from the Method |
| **retention** | `retain_best` — keep the best Y |
| **Claim** | **verified**: Y is measured on data the search never saw |

The same `Accuracy` evaluator class serves both roles; only the data differs:

```python
x={"calib": Accuracy(train_cases)},
y={"heldout": Accuracy(holdout_cases)},
```

That is the normal way to build an X/Y pair when the difference is the split,
not the measurement.

## When to use it

Whenever you are searching for a better artifact and want to claim the result
generalizes: prompt search, hyper-parameter search, policy tuning. It is also
the inner building block of larger designs.

## What to watch

- **Overfitting to X is visible.** If the X curve keeps improving while Y
  flattens or declines, the search is fitting the training cases. That
  divergence is the whole reason Y exists.
- `retain_best` keeps the best Y candidate, not the last one. The Method\'s
  final proposal is not automatically its best.
- Y noise sets your resolution. Measure it before trusting a small gain —
  see [designing an experiment](../development/workflow.md).

## Next

- [test-time adaptation](test-time-adaptation.md) — when there is no held-out set
- [meta-optimization](meta-optimization.md) — searching over *how* to search
