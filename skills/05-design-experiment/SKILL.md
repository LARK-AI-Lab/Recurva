---
name: 05-design-experiment
description: Use when choosing data splits, baselines or repeat counts for a Recurva experiment.
---

# Design the experiment

Decide what evidence would change your mind before spending the full budget.
Use a small pilot to choose a repeat count and estimate cost.

## Splits

For transfer studies, define disjoint splits before the first real run.

| Split | Used for | Visible to |
|---|---|---|
| **stream** | the tasks the algorithm actually improves on | the Method, as X |
| **val** | the held-out Y measured during the run | sealed; the developer, retention, or an authorized parent |
| **test** | the final evaluation of what the run produced | nobody until the run is over |

Keep test tasks untouched until selection is complete. If you use validation
for selection, retest the winner and baseline together on the test tasks.

For [test-time adaptation](../../docs/source_en/recipes/test-time-adaptation.md),
X evidence and the sealed Y grade come from the **same instance**. A separate
validation split is optional. Compare against the starting artifact on that
instance and limit the claim to it. To claim transfer, use independent tasks.

When each category has its own library, keep the streams separate in the
analysis. Record the unit of comparison and how categories will be weighted.

## Baseline

Pair the unmodified artifact and each candidate on the same tasks with
matched budgets, repeat counts and grading rules.

For a change to a single rule, compare two configurations that differ only
in that rule. For example, the [Office variants](../../examples/harness2/README.md)
let you compare the same validation measurements with and without a rule
that filters new library entries.

## Repeats: measure the noise first

**Do this before committing to the real run.** Pick a handful of
(artifact, task) pairs, run each 3–5 times, and compute the spread.

Compute the mean and median within-pair standard deviation. Inspect the
noisiest pairs. Compare the uncertainty of the paired difference with the
smallest effect that would justify changing the algorithm. Increase repeats
or narrow the question if the pilot shows that the budget is inadequate.

Pilot on validation tasks where available. In the Office example, after
the [doc-ops stream run](../../examples/harness2/README.md), use

```bash
python -m examples.harness2.evaluate --runs runs/office --split val --repeats 3 --only effective-control-state-L5-036,base:doc-ops --out runs/office-pilot
```

`--only` filters baselines too. Verify both harness names, task IDs, expected
counts and actual grade coverage before computing noise. For a standalone
project, use its own evaluation command with the same pairing checks.

## Which Y to trust

Same-task Y measures performance on the current task. Held-out Y measures
transfer to a separate set of tasks. If the parent uses that score to choose
what to retain, reserve an independent test split for the final comparison.

## Pre-register the claim

Write down, before running:

- the comparison (which arm against which baseline, on which split)
- the statistic (mean over tasks? over repeats first, then tasks?)
- the interval method and the units to resample, keeping matched observations paired
- what result would make you abandon the hypothesis

The last one matters most. If no outcome would change your mind, the
experiment is decoration.

## Sanity checks on the design

- Does your budget parameter leave more than one candidate at the selection
  step? At `k=1` selection is trivial.
- Is the order of stream tasks fixed and recorded? If you shuffle, record the
  seed.
- For transfer studies, can the Method access any test data through a library
  or a cache written during the stream?

## Gate

You have a measured number for the noise, your repeat count is justified
against it, and the comparison and interval method are written down before the
run starts.
