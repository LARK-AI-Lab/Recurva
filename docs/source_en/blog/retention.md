---
orphan: true
order: 1
category: Evaluation
chart: climb
summary: In a five-step climb, the best candidate arrives one step before the end. What does the method know, and what does the runtime keep?
---

# Why the fourth step wins

The smallest experiment in the [quick start](../get-started/quickstart.md)
walks up the integers. Its method starts at zero and adds one at each step.
Its evaluator rewards proximity to three.

Those rules agree until the method reaches three. Then the method takes
one more step.

| Step | Candidate | Score |
| ---: | ---: | ---: |
| 1 | 0 | -3 |
| 2 | 1 | -2 |
| 3 | 2 | -1 |
| 4 | 3 | 0 |
| 5 | 4 | -1 |

## Two decisions in one run

The method decides **what to try next**. It reads the last integer from
the X feedback and increments it. The layer's controls allow five steps.
There is no rule telling the method to stop at the peak.

Retention decides **what to keep**. The default policy compares candidates
by their Y objective. The fourth candidate has the highest score, zero,
so the result retains `climb-1/s4/c0`.

## Read the report

Run the [complete example](../get-started/quickstart.md) first, then
inspect the recorded experiment:

```bash
python -m recurva.report runs/climb
```

The report shows `Y*` because the developer can inspect evaluations that the
method could not read through its API. This example deliberately uses the same
scorer for X and Y. It demonstrates visibility and retention, not performance
on independent test data.

For a comparison with separate validation tasks, see
[When the ranking reverses](ranking.md).
