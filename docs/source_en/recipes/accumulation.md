# accumulation

Two layers. The **outer layer accumulates a library along a stream of tasks**.
For each task its trusted Evaluator starts an inner run, which adapts on that
instance (see [test-time adaptation](test-time-adaptation.md)) using the library
as a starting point, and writes one new lesson at the end. The outer layer folds
that lesson into the library for the next task. The next starting pass count
uses the mean of all earlier lessons, scaled by the input length. A failed
child stops the stream before its lesson enters the library.

```bash
python -m recipes.accumulation.recipe --out runs/acc
```

This is the skeleton of the Harness² outer layer — harnessing-level recursion.

## The shape

| | |
|---|---|
| **outer targets** | the library |
| **outer X** | what the inner layer produced: the adopted artifact and its lesson |
| **outer Y** | **none** |
| **inner** | a full test-time adaptation run per task |
| **Claim** | the outer layer's result is **unverified** |

## Why unverified, and why that is fine

The outer layer never compares two libraries. It appends. With nothing sealed
from it and nothing to choose between, there is no measurement that could show
one library is better than another.

That is a legitimate design — it is what the published Harness² does — but the
write-up has to say so. "The library grew and tasks were solved" is not
"the library made later tasks easier". Those are different claims and only the
second needs evidence.

```{tip}
If you want that second claim, give the outer layer its own sealed Y and
something to choose between. That turns this into
[meta-optimization](meta-optimization.md).
```

## What to watch

- Compare runs with and without the library on the same tasks and budget.
- To control admission, see how the [P2 variant](../examples/harness2.md#variants)
  uses validation scores to filter lessons.
- Accumulated text costs tokens on every later task. Watch the size.

## Next

- [meta-optimization](meta-optimization.md)
- [Harness²](../examples/harness2.md) — this pattern on a real benchmark
