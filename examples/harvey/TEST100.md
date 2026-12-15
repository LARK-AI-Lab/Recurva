# Harvey LAB fixed 100-task evaluation

The run used seed 42 to fix the task order. Each of the 24 practice areas started
with an empty experience library. Practice areas could run in parallel, with tasks
processed sequentially within each area. Base and Harness² (`k=1`) each had
100 submissions scheduled. DeepSeek-V4.1-Flash-1017 answered tasks and GLM-5.3
edited the harness. Offline grading by Kimi-K3 was scheduled after both arms
had sealed every area.

## Interim results on December 2, 2026

**Single graded development task.** Both arms submitted answers for
`banking-finance/identify-term-sheet-issues`. Kimi-K3 awarded each answer
29 of 34 criteria (85.29%). Neither passed all criteria. The difference was
0 percentage points on a sample of one. Base reused a sealed submission from
an earlier run of this task. Its execution version and trajectory format
differed from those of the Harness² run. The accompanying usage records
list each arm separately and count the shared Base run once.

**Main evaluation.** The table shows progress at 14:30 Beijing time.
A deliverable means the parent task received files. Formal grading was
deferred until both arms had sealed all areas.

| Progress at 14:30 | Base | Harness² (k=1) |
|---|---:|---:|
| Results received by the parent task | 49 | 2 |
| Results with deliverables | 47 | 2 |
| Sealed areas out of 24 | 11 | 0 |

Between 14:00 and 14:30, the run received 22 successful model responses.
Their retry histories recorded 44 premature stream endings and 18 rate limits.
At 14:27, the second antitrust task finished probing both candidates and
entered composition.

**Lesson transfer.** The first antitrust task produced a reflection, but the
executor missed it because of an extra directory level. Neither proposal for
the second task received the lesson. In the energy area, the first task
added one lesson and both proposals for the second task read it.

An offline replay with fix `fed15f1` included the first antitrust lesson in
both proposal inputs for the second task. The energy control inputs were
byte-for-byte identical. The replay made zero model calls and verified only
the proposal inputs. The live counts at 14:30 reflect the old reader.

The original run directory contains `results/2026-12-02.json` with the results,
per-role usage, and replay counts. This repository does not include that file.

## Resume and recovery

The live monitor (`watch_test100.py`) and recovery utilities
(`prepare_area_recovery.py`, `recover_test100_areas.py`, and `recover_base.py`)
were specific to this run. The original project omitted them from v0.1.0.
See the deletions after commit `60dc3da` in that project's history to recover them.

The `run_test100` coordinator skips sealed arms and automatically passes
`--resume` for unfinished runs with intact event logs. A run in the terminal
`failed` state cannot resume in place. Identify the failure first. Requests
without final usage data may still have incurred charges.

Once both arms of each selected area are sealed, use
`python -m examples.harvey.grade_pilot --grade-selected --provider-quota`.
Pass the original `--project` and `--specs`, a fresh `--output`, and one
`--cohort <area>=<directory>` per selected area. The grader checks areas
and task order against the fixed manifest. The four-area report used the
nine tasks in those areas as its denominator.

## Validate streaming usage on new runs

In the single-task finance smoke test, Harness² retried twice at sequence 70
and four times at sequence 82 because usage was missing. In a separate test
capped at 32 tokens, the gateway returned empty usage in the stop frame,
then full usage with empty `choices` in the next frame. The raw frames from
the two earlier long calls were unavailable, so they could not establish
whether usage was omitted or the stream ended early.

For new runs, use `python -m examples.harvey.run_with_strict_stream` in place
of `run_with_key`. Use the same project, spec, run, and split arguments with
a fresh run directory. This entry point accepts only a separate usage frame
consistent with completion and ignores placeholder values in the finish frame.
An ambiguous outcome after dispatch returns `unknown`. Explicit gateway
admission rejections remain retryable. All areas in the original comparison
kept the transport policy selected at launch.

## Generate the aggregate report

```bash
python -m examples.harvey.aggregate_test100 --project "$PROJECT" --run "$RUN" --output "$REPORT"
```

Set `REPORT` to a new directory outside the run directory. The original monitor
also accepted `--project "$PROJECT" --report-output "$REPORT"` to export the
paired report as soon as it was ready. Share the Markdown with the SVG files
from the same directory. Use the JSON to recompute the statistics.

**Partial** averages the fraction of criteria passed per task, weighting all
100 tasks equally. **All-Pass** is the fraction of tasks that pass every
criterion. Both metrics include paired differences and bootstrap intervals.
Task difficulty and area composition can affect comparisons between first
and subsequent tasks. Check which lessons each task actually read. Grader
errors remain pending, while confirmed task failures count as zero.
