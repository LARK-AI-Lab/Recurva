---
name: rsi-design-experiment
description: Node 5 of the Recurva SOP. Choose splits, a baseline and a repeat count before spending compute, and measure the noise floor first so the result can be interpreted.
---

# Design the experiment

Decide what evidence would change your mind before spending the full budget.
Use a small pilot to choose a repeat count and estimate cost.

## Splits

Three disjoint sets, decided before the first real run:

| Split | Used for | Visible to |
|---|---|---|
| **stream** | the tasks the algorithm actually improves on | the Method, as X |
| **val** | the held-out Y measured during the run | sealed; the developer, retention, or an authorized parent |
| **test** | the final evaluation of what the run produced | nobody until the run is over |

val and test must be disjoint from each other, not just from stream. val is
consulted during the run, so it is no longer held out by the end of it.

When each category has its own library, keep the streams separate in the
analysis. Record the unit of comparison and how categories will be weighted.

## Baseline

Evaluate the unmodified starting artifact on **the same test tasks, with the
same number of repeats**, in the same run. A baseline measured separately, or
with fewer repeats, is not comparable.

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

Use `examples/harness2/evaluate.py` with `--repeats N` and `--only` to
calibrate a subset of harnesses. Use the validation split for the pilot.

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
- Is anything about the test set reachable from the Method? Including
  indirectly, through a library or a cache written during the stream.

## Gate

You have a measured number for the noise, your repeat count is justified
against it, and the comparison and interval method are written down before the
run starts.
