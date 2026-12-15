# Run Harness² on WorkBuddy-Bench Office

This example runs [Harness²](https://github.com/google-research/harness2) on Recurva.
The inner loop improves the agent's prompts, skills, and scripts for one task.
The outer loop stores lessons in a library shared by tasks in the same category.
Start with `run.py` for the command-line interface and `recipe.py` for both loop layers.

## Offline checks

Run these commands from the repository root. Tests use simulated tasks and models
and require no Docker installation, dataset, or API key.

```bash
uv sync --locked
.venv/bin/python -m pytest -q examples/harness2/tests
```

## Run benchmark tasks

1. Start Docker and check that your user can run `docker info`.
2. Before starting Python, set `H2_WORKBUDDY_ROOT` to a trusted local checkout of WorkBuddy-Bench.
   It must contain `datasets/wb-bench-office-v1.0/tasks/` and
   `datasets/wb-bench-office-v1.0/shared/verifier/`. Grading loads Python code from the checkout.
3. Set `LLM_BASE_URL`, `LLM_API_KEY`, and `H2_MODEL` in `.env` at the repository root.
   The endpoint must support OpenAI-compatible Chat Completions and tool calls.
   Both task execution and grading incur model usage costs.

Check the model, container, and grader on one validation task.

```bash
export H2_WORKBUDDY_ROOT=/path/to/workbuddy-bench
.venv/bin/python -m examples.harness2.evaluate \
    --base-only --categories doc-ops --split val --limit 1 --out runs/office-smoke
```

Run the `stream` tasks for one category in the order specified by `splits.json`.

```bash
.venv/bin/python -m examples.harness2.run --category doc-ops --out runs/office
.venv/bin/python -m recurva.report runs/office/experiment
```

The run writes a summary to `runs/office/summary.json` and stores snapshots and
the event log in `runs/office/experiment/`. To resume an interrupted run, append
`--resume` to the original run command. With `--category all`, each category runs
separately and writes to `<out>/<category>/`.

## Choose a variant

All three entry points share task splits and execution code.
Use a separate output directory for each variant.

| Entry point | Behavior |
|---|---|
| `examples.harness2.run` | Records the current task's score. Candidate selection and lesson admission are score-blind. |
| `examples.harness2.plus.run --variant P1` | Also evaluates candidates on the same category's validation split (`val`). Scores remain sealed from the inner method. |
| `examples.harness2.plus.run --variant P2` | The outer layer admits a lesson only when the adopted candidate beats the baseline on validation. If comparable scores are missing, it applies the default admission rule and records `no_y`. |

```bash
.venv/bin/python -m examples.harness2.plus.run --variant P1 --category doc-ops --out runs/p1
.venv/bin/python -m examples.harness2.plus.run --variant P2 --category doc-ops --out runs/p2
```

After the run, evaluate the adopted candidates and baseline on the independent
`test` split. This command reads the default run. Change `--runs` and `--out` to
evaluate a different variant.

```bash
.venv/bin/python -m examples.harness2.evaluate \
    --runs runs/office --split test --repeats 1 --out runs/office-test
```

Results go to `runs/office-test/test_summary.json`. If you ran with `--category all`,
pass the individual category subdirectories to `--runs`.

## File guide

| File | Purpose |
|---|---|
| `run.py` | Parses task and concurrency options, starts or resumes a run, and writes the summary. |
| `recipe.py` | Defines both loop layers, the shared executor, visible feedback (X), and sealed evaluation (Y). |
| `recursion.py` | Implements candidate proposals, composition, selection, reflection, and the experience library. |
| `harness.py` | Defines editable files, validates their contents, and assembles the system prompt. |
| `prompts.py` | Holds stage prompts adapted from Google's Harness² `harness2/core/prompts.py` (Apache-2.0). |
| `agent.py` | Runs model sessions, handles tool calls, and checks stopping conditions. |
| `llm.py` | Loads model settings and handles requests, retries, and usage accounting. |
| `workbuddy.py` | Loads tasks, manages Docker sandboxes, and invokes the upstream rule-based and model-based graders. |
| `rollout.py` | Runs one task, collects deliverables, and requests a grade. |
| `splits.py`, `splits.json` | Generate and store the fixed stream, validation, and test splits. |
| `evaluate.py` | Loads candidates from completed runs and supports baseline-only and repeated evaluations. |
| `baseline.py` | Runs the baseline alone and writes to `--out`. |
| `standalone.py` | Runs Harness² outside the Recurva scheduler. Pass comma-separated task IDs to `--tasks` and a directory to `--out`. |
| `plus/run.py` | Selects P1 or P2 and delegates to the default runner. |
| `plus/variants/p1.py` | Adds validation to the inner layer. |
| `plus/variants/p2.py` | Uses validation scores to decide which lessons enter the library. |
| `tests/test_harness2.py` | Tests task execution, selection, recovery, and evaluation offline. |
| `tests/test_harness2_plus.py` | Tests the variant entry points, validation scores, and admission rules. |
