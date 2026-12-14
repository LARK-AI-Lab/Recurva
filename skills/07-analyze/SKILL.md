---
name: rsi-analyze
description: Node 7 of the Recurva SOP. Turn the event log into intervals rather than point estimates, check whether the run's Y predicted anything, and write a claim the evidence supports.
---

# Analyze

The run finished. The job now is to find out what it does **not** show, before
writing what it does.

## Generate the report from the log

Do not transcribe numbers by hand. Write a script that reads the run
directories and emits the prose, tables and figures, so re-running it
reproduces the report exactly.
Start from the built-in views:

```bash
.venv/bin/python -m recurva.report <exp> --csv metrics.csv --html report.html
.venv/bin/python -m recurva.report <exp> --json        # machine-readable
.venv/bin/python -m recurva.report <exp> --price input_tokens=0.3,output_tokens=1.2
```

The report is a developer view: sealed Y records are included and marked `*`.

## Estimate uncertainty

Compare each candidate with the baseline on the same tasks. Average repeats
within each task first. If you bootstrap the paired difference, resample
each task together with its results from both arms. When tasks share a
library, account for dependence within each stream.

Report the estimate, interval, number of independent units, and resampling
method. If the interval includes zero, describe the range of effects the
data still support.

## Checks worth running

- Compare the first repeat with the average across repeats. Identify which
  tasks drive any difference.
- Check both the mean and median of the within-task standard deviations.
- Compare each candidate's validation gain with its independent test gain.
  State how many comparisons you made and how you handled multiplicity.
- For an experience library, compare runs with and without access to the
  library under the same budget. Growth alone cannot establish an effect.

## Write the claim

Separate observations about the mechanism, such as how many lessons the
gate admitted, from claims about the resulting task performance. Give
each outcome its own uncertainty estimate and describe the limitations
that most affect interpretation.

## Close the loop

Node 1 asked what claim the experiment would support. Compare it with what you
can now actually say. Where they differ, write down why — that gap is the most
useful thing the run produced, and it is the input to the next node 1.

## Gate

Every headline number carries an interval; the claim is no stronger than the
interval allows; the limitations are listed in order of evidential support.
