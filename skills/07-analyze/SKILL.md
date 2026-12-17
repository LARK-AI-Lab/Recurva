---
name: 07-analyze
description: Use when estimating uncertainty or interpreting the results of a Recurva experiment.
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
python -m recurva.report runs/tune --csv metrics.csv --html report.html
python -m recurva.report runs/tune --json        # machine-readable
python -m recurva.report runs/tune --price input_tokens=0.3,output_tokens=1.2
```

The report is a developer view: sealed Y records are included and marked `*`.

CSV contains metric points and JSON contains run summaries. For paired
analysis read the underlying cases. For example, inspect the Office pilot
from node 5 and preserve each repeat, including missing grades.

```python
import json
from pathlib import Path

path = Path("runs/office-pilot/val_summary.json")
report = json.loads(path.read_text(encoding="utf-8"))
for arm, row in report["harnesses"].items():
    for task, scores in row["per_rep"].items():
        for rep, score in enumerate(scores):
            print(arm, row["category"], task, rep, score)
```

Check graded versus expected counts. Join missing observations to
`eval.finished` → `record.cases` or `eval.failed` in the experiment log to
record missingness reasons. Keep run identity when combining arms. Report
coverage and the rule used to handle incomplete pairs.

## Estimate uncertainty

Compare each candidate with the baseline on the same tasks. Average repeats
within each task first. If you bootstrap the paired difference, resample
each task together with its results from both arms. When tasks share a
library, resample whole independent streams and preserve the planned weighting.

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
interval allows; list limitations by how much they affect interpretation.
