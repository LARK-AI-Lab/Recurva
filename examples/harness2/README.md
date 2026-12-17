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
`--resume` to the original run command. Keep the same ordered tasks, model,
variant, seed harness and `--k`. For evaluation, keep the same harnesses, split,
limit and repeats. Use a new `--out` if the plan changes or the old log does not
record it.

Explicit `--tasks` must belong to one category. With `--category all`, each category runs
in its own process and writes to `<out>/<category>/`. Each process shares its
`--docker-slots` limit across stream and validation tasks. The parent waits
for all categories and exits nonzero if any of them failed.

## Choose a variant

All three entry points share task splits and execution code.
Use a separate output directory for each variant.

| Entry point | Behavior |
|---|---|
| `examples.harness2.run` | Records the current task's score. Candidate selection and lesson admission are score-blind. |
| `examples.harness2.plus.run --variant P1` | Also evaluates candidates on the same category's validation split (`val`). Scores remain sealed from the inner method. |
| `examples.harness2.plus.run --variant P2` | The outer layer admits a lesson only when the adopted candidate beats the best baseline on validation. The candidate and every baseline must have complete validation results. |

```bash
.venv/bin/python -m examples.harness2.plus.run --variant P1 --category doc-ops --out runs/p1
.venv/bin/python -m examples.harness2.plus.run --variant P2 --category doc-ops --out runs/p2
```

The final library includes the last task's accepted lesson, even after resume.

After the run, evaluate the adopted candidates and baseline on the independent
`test` split. This command reads the default run. Change `--runs` and `--out` to
evaluate a different variant.

```bash
.venv/bin/python -m examples.harness2.evaluate \
    --runs runs/office --split test --repeats 1 --out runs/office-test
```

Results go to `runs/office-test/test_summary.json`. If you ran with `--category all`,
pass the individual category subdirectories to `--runs`. Evaluate runs with
overlapping task IDs separately. To restrict evaluation, list every desired
name in `--only`, including the baseline (for example, `--only TASK_ID,base:doc-ops`).
Unknown names stop evaluation before model setup. Raw rollouts use `rollouts/cN/`,
where `N` is the zero-based candidate index in the evaluation commit.

## Reading results

The stream summary reports the adopted score and candidate rewards. The
evaluation summary includes `graded` and `expected` counts and individual
scores under `per_rep`. A failed rollout leaves other repeats intact.
A missing grade is `null`, not a zero or a rule-only
substitute for a required model grade. An incomplete task has no mean, and
the harness mean requires every requested task and repeat. The runners write
the available results and exit nonzero on incomplete grading.

For a seed-only run on explicit tasks, use `examples.harness2.baseline`.
To run the adaptation loop without Recurva, use `examples.harness2.standalone`.
Both accept `--tasks id1,id2 --out DIR`.
