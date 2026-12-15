# Harness² on Recurva for the Harvey Legal Agent Benchmark

> [!IMPORTANT]
> **Online execution and offline grading require external task code.**
> This repository does not include `gear_tasks.harvey`, and `uv sync --extra harvey`
> does not install it. You also need the Harvey LAB source and task data.
> The default profile loads the original Harness² source as well.
> Check the [external dependencies](#external-dependencies) before running the example.
> Some integration tests skip when dependencies are missing. The core Recurva package
> works independently.

This example runs two score-blind loop layers of Harness² (`k=1`) on Harvey LAB.
It supports a single arm or a paired comparison of `base` and `h2-rear-k1` on
100 fixed tasks across 24 practice areas. It includes run telemetry and offline
grading with Kimi-K3. See [TEST100.md](TEST100.md) for the original run,
recovery procedures, and streaming usage checks.

## External dependencies

Run `uv sync --extra harvey` from the repository root to install the Python helper
dependency. Point `--project` at the separate checkout labeled `<project>` below.

| Location | Required files and purpose |
|---|---|
| `<project>/downstreams/tasks/src/gear_tasks/harvey/` | The external task package. `budget.py` tracks usage, `online/backend.py` validates the source inventory, and `online/worker.py` provides execution and grading entry points. Validation also reads `online/vm_transport.py` and `online/protocol.py`. |
| `backend.lab_root` in the spec | The pinned Harvey LAB checkout provides `harness.adapters.base` and evaluation materials. Execution also requires Podman. |
| `author_root` and `author_inventory` in the spec | Non-`legacy` profiles in `run_with_key.py` need the upstream Harness² checkout and its inventory to load `harness2/substrate/opencode.py`. |
| `<project>/.runtime/harvey-harness2-data-20261112-001/` | Task data. |
| `<project>/downstreams/tasks/docs/harvey-harness2/` | The task split (`split.lock.json`) and fixed test order (`stream-orders.json`). |

## How it works

### Two loop layers

`team_experiment.py` defines both layers. The outer layer (`harvey-stream`) processes
one practice area in a fixed order, passing the updated state and the area's
experience library (`head`) to the next task. The inner layer (`harvey-task`)
runs one of two arms.

- `base` takes one `reference` step per task, always using the initial harness `H0`.
- `h2-rear-k1` takes up to three steps. It runs `base` (`reference`), explores
  `invariant` and `domain` in parallel (each runs `propose` and `probe`), then
  runs `aggregate` (`compose`, `final`, and `reflect`).

The online run uses `y={}` and `retention=retain_none`. The `no_scores` check in
`online/planner.py` keeps scores and rubric fields out of the online state.
The run writes `sealed.json` on completion.

### Execution and grading

For each stage, `LabExecutor` starts `lab_worker.py` in an isolated subprocess.
The pinned Harvey LAB agent runs in a Podman container and can edit
`system_prompt.md` and `skills/**`. The worker sends messages and tools back to
the host as JSON over standard input and output. On the host,
`await ctx.chat(..., model=role)` schedules model calls, tracks usage, and logs
events to `events.jsonl`. You can configure separate `solver` and `improver` models.

Once an area is sealed, an independent LAB judge such as Kimi-K3 evaluates
the submissions referenced in `sealed.json` against each criterion. The report
includes Partial, All-Pass, paired differences, and bootstrap intervals.

## File guide

```text
examples/harvey/
├── README.md                  # Setup and commands
├── TEST100.md                 # Run notes and recovery procedures
├── online/                    # Online state, data views, feedback and evidence
│   ├── planner.py             # Score-blind k=1 stage planning and state transitions
│   ├── protocol.py            # Evidence assembly, lesson parsing and execution checks
│   ├── data.py                # Public actor task views and digest checks
│   └── feedback.py            # Stage feedback and harness validation
├── team_experiment.py         # HarveyExperiment and both layer definitions
├── lab_executor.py            # Bridge between the Podman worker and ctx.chat
├── lab_worker.py              # Run actor_sync in the original LAB environment
├── author_prompts.py          # Harness² proposal, composition and reflection prompts
├── author_trajectory.py       # Trajectory rendering and compact byte limits
├── pilot_provider.py          # OpenAIProvider adapter with a usage ledger
├── key_provider.py            # Key rotation, rate-limit backoff and recovery quotas
├── strict_stream_provider.py  # Validation of separate streaming usage frames
├── run_pilot.py               # Single development arm and runtime source_hashes
├── run_with_key.py            # Resumable single arm with provider quotas
├── run_with_strict_stream.py  # Single arm with strict stream validation
├── prepare_test100.py         # Task manifest and specs for all 24 areas
├── run_test100.py             # Coordinator for paired Base and Harness² runs
├── grade_pilot.py / offline_judge_worker.py / offline_outputs.py # Offline grading
├── harness_audit.py / transfer_audit.py / test100_telemetry.py   # Audits and telemetry
└── pilot_report.py / aggregate_test100.py                        # Reports
```

## Commands

Run from the repository root after setup. Replace the angle-bracket placeholders
with your own paths and area names.

```bash
# 1. Run one development arm.
.venv/bin/python -m examples.harvey.run_pilot \
  --project <project-root> \
  --spec <arm.spec.json> \
  --run <run-dir>

# 2. Run the paired 100-task comparison across 24 areas.
# By default, grading starts once all areas are sealed and writes to <run-root>/graded.
.venv/bin/python -m examples.harvey.run_test100 \
  --project <project-root> \
  --specs <run-root>/specs \
  --out <run-root> \
  --primary-env <primary.env> \
  --second-env <second.env>

# 3. Build the report from <run-root>/specs and <run-root>/graded.
# Pass --specs and --grades to use other directories.
.venv/bin/python -m examples.harvey.aggregate_test100 \
  --project <project-root> \
  --run <run-root> \
  --output <report-dir>

# Optional if you used --skip-grade or want to grade selected sealed areas.
.venv/bin/python -m examples.harvey.grade_pilot \
  --project <project-root> \
  --specs <specs-dir> \
  --output <grade-out> \
  --provider-quota \
  --grade-selected \
  --cohort <area>=<run-root>/<area>
```

New runs write logs and snapshots under `recurva/` in the run directory.
Readers and resume logic continue to use `gear/` for older runs that have only
that directory. Trajectory format identifiers stay unchanged so historical
records can still be verified.

## Regression tests

The local regression suite needs no container or network access.

```bash
.venv/bin/python -m pytest -q examples/harvey/tests
```

Integration tests read `RECURVA_HARVEY_TASK_PACKAGE`, `RECURVA_HARVEY_LAB_SOURCE`,
and `RECURVA_HARVEY_AUTHOR_SPEC`. The aggregation tests search parent directories
of the test file for `downstreams/tasks/docs/harvey-harness2/stream-orders.json`.
