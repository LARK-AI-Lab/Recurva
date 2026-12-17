# Harness² on Harvey LAB

This example compares a fixed harness (`base`) with a score-blind adaptation
loop (`h2-rear-k1`) on the same 100 tasks across 24 practice areas. It is
**not a standalone benchmark distribution**. The task package, data, LAB
checkout and arm spec are external. The offline tests use synthetic inputs.

## Setup

Run `uv sync --locked --extra harvey` from the repository root. Set `PROJECT`
to a trusted external checkout containing:

- `downstreams/tasks/src/gear_tasks/harvey/`: accounting, backend and worker code.
- `downstreams/tasks/docs/harvey-harness2/`: pinned `split.lock.json` and
  `stream-orders.json`.
- `.runtime/harvey-harness2-data/`: pinned `data-readiness.json` and
  `actor-inputs/`. Set `RECURVA_HARVEY_DATA_ROOT` to use another directory.
  Relative paths resolve against `PROJECT`. A single older dated directory
  is recognized when the default is absent.

Set `TEMPLATE` to an existing development arm spec with `stream`, `h0` and
`backend` settings. The pinned Harvey LAB checkout (`backend.lab_root`) and
Podman are required for execution. The default context profile also needs
the upstream Harness² checkout and inventory (`author_root`, `author_inventory`).

## Paired comparison

Set `RUN` to a new run directory and `REPORT` to a new directory outside it.
Keep both credential files outside the repository. The primary file needs
`OPENAI_API_KEY` and an HTTPS `OPENAI_BASE_URL`; the second needs `SECOND_API_KEY`.
The coordinator sets `RSI_LAB_API_KEY` and `RSI_LAB_BASE_URL` for subprocesses.
Use these names for `backend.credentials.api_key_env` and `base_url_env` in the
spec. Check the solver, improver and judge model options before running.
Execution and grading incur model usage costs.

```bash
.venv/bin/python -m examples.harvey.prepare_test100 \
  --project "$PROJECT" --template "$TEMPLATE" --output "$RUN/specs"

.venv/bin/python -m examples.harvey.run_test100 \
  --project "$PROJECT" --specs "$RUN/specs" --out "$RUN" \
  --primary-env "$PRIMARY_ENV" --second-env "$SECOND_ENV"

.venv/bin/python -m examples.harvey.aggregate_test100 \
  --project "$PROJECT" --run "$RUN" --output "$REPORT"
```

Preparation, execution and grading check the pinned split and task order.
The coordinator skips sealed arms. Resume interrupted arms only with intact
logs and unchanged execution settings and source hashes. Otherwise start a
new run. A missing usage report does not imply that a request was free.

- The default grader waits for all areas and writes to `$RUN/graded`.
  Full comparisons require matching execution identities.
- For a proper subset, use `--areas AREA ... --grade-selected`. Results go
  to `$RUN/graded-selected`; use `--graded-subdir` for a fresh output directory.
  For historical runs, `--allow-mixed-versions` requires a shared recorded
  execution version in each pair. Subset results cannot replace the full comparison.
- With `--skip-grade`, run `examples.harvey.grade_pilot` separately with
  `--provider-quota`, the original `--project` and `--specs`, a fresh `--output`
  and one `--cohort AREA=PATH` per area. Pass `--grade-selected` for a subset.
  Standalone commands read credentials from the environment directly.

**Partial** averages the fraction of criteria passed per task. **All-Pass**
counts the fraction of tasks passing every criterion. Both weight tasks
equally. The primary intervals resample paired task differences. Because tasks
within a practice area can share lessons, the report also gives a sensitivity
interval in `overall.area_cluster_ci95`. It resamples entire areas with replacement
and pools all paired tasks in each draw, preserving equal weight per task.
Confirmed task failures score zero. Missing grades remain pending and suppress
both overall intervals.

## Single-arm runs

Use `examples.harvey.run_pilot --project "$PROJECT" --spec "$TEMPLATE" --run "$RUN"`
for a development arm with a pre-existing budget ledger. For provider quota,
use `examples.harvey.run_with_key`. For a fresh run that requires a separate
streaming usage frame, use `examples.harvey.run_with_strict_stream`.

## Offline tests

```bash
.venv/bin/python -m pytest -q examples/harvey/tests
```

Optional integration tests read `RECURVA_HARVEY_TASK_PACKAGE`,
`RECURVA_HARVEY_LAB_SOURCE` and `RECURVA_HARVEY_AUTHOR_SPEC`. No external
checkout is needed to test paired aggregation and missing-grade handling.
