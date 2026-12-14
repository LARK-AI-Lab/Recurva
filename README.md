# Recurva

Recurva is a Python runtime for **explicit recursive self-improvement via nested loops**. A layer improves a
target, and an outer layer may improve that inner improvement process. The
developer chooses the algorithm, objectives, nesting and policies; the
infrastructure schedules the layers, keeps visible (X) and sealed (Y)
evaluation apart, accounts for budgets, and records everything in an event
log you can observe and resume from. Nesting alone is not evidence of
successful recursive self-improvement.

Using it feels like tuning a training algorithm:

1. **Design** each layer's loop (Method, X/Y evaluators, objective, retention,
   budget) and how layers nest (an outer Evaluator runs an inner layer).
2. **Run and debug**: execution goes outside-in (the inner run depends on the
   outer candidate being evaluated) and results return inside-out (the outer
   layer observes what the inner improvement produced). No framework
   timeouts; only declared budgets stop work. Interrupt and resume at will.
3. **Observe** the event log: run tree, curves, usage, latency.

**[Documentation](docs/source_en/index.rst)** — installation, concepts, guides,
recipes and worked examples. Build it with `make docs-deps docs` and open
`docs/source_en/_build/html/index.html`.

## Quick start

Install the runtime from the repository root with Python 3.12 or newer.

```bash
python -m pip install .
```

A layer specifies its method, evaluators and retention policy. The method
can read released X feedback. Held-out Y scores guide retention and stay
hidden from that method. The following script runs locally without a model
or a dataset.

```python
import asyncio

from recurva import (
    Candidate, Commit, Controls, EvaluationRecord, Experiment,
    LayerDefinition, MethodBase, primary_metric,
)

class Climb(MethodBase):
    async def step(self, ctx):
        x = ctx.read_json(ctx.targets.base("x"))
        views = ctx.feedback.views()                  # released X feedback only
        if views:
            x = views[-1].payload["calib"]["diagnostics"]["x"] + 1
        return Commit([Candidate({"x": ctx.put_json(x)})])

class Score:
    async def evaluate(self, cand, ctx):
        x = ctx.read_json(cand.targets["x"])
        return EvaluationRecord(metrics={"score": -abs(x - 5)}, diagnostics={"x": x})

layer = LayerDefinition(name="climb", targets={"x": 0}, method=Climb,
                        x={"calib": Score()}, y={"heldout": Score()},
                        objective_y=primary_metric("score"), controls=Controls(max_steps=6))
result = asyncio.run(Experiment("runs/climb").run(layer))
print(result.retained)
```

Observe any experiment from its event log:

```bash
python -m recurva.report runs/climb --csv metrics.csv --html report.html
```

Runtime services, all driven by the event log:

- **Interrupt and resume.** SIGINT/SIGTERM (or `exp.interrupt()`) runs shutdown
  hooks, cancels the run tree and records it as interrupted;
  `Experiment(dir).run(defn, resume=True)` continues every run after its last
  committed Step. Finished child runs are reused, interrupted ones resumed.
- **Shared execution.** `LayerDefinition(execute=...)` runs each candidate once;
  X and Y evaluators read the same result via `ctx.execution()` and disclose
  only their part (the result is stored sealed).
- **Models.** Declare providers on the `Experiment` (`OpenAIProvider` for any
  OpenAI-compatible endpoint). `await ctx.chat(...)` on the event loop, or
  `ctx.sync_model()` from worker threads (agent loops): every call is charged
  and budget-checked as it happens.
- **Budgets** are the only hard limits: declare them per layer or per edge
  (`hard`, `soft`, `observe`). There are no framework timeouts.
- **Report:** run tree with live progress, curves, usage by source (`*` =
  sealed), model-call latency and retries, framework overhead, `--price` cost.
- **Curves in TensorBoard:** `python -m recurva.tensorboard <exp> [--follow]`
  exports the log grouped by layer level (`layer_0` = innermost, larger = outer):
  `layer_L/metrics_x/*` and `layer_L/metrics_y/*` with one curve per candidate
  name plus a `main` curve, per-step basics (`layer_L/basics/step_seconds`,
  tokens, cost, `child_runs`, ...) and your own `ctx.metric(...)` curves under
  `layer_L/custom/*` (optional extra `[tensorboard]`).

Reusable algorithm patterns (which layer optimizes what, what X and Y are, who
consumes Y, when an improvement counts as verified) are in
[`recipes/`](recipes/README.md). A real two-layer experiment (Harness² on WorkBuddy-Bench Office with a live LLM and
docker) is in [`examples/harness2/recipe.py`](examples/harness2/recipe.py).

Use the [development skills](skills/README.md) to build your own algorithm
with a coding assistant. In Claude Code, run `/rsi-dev`. With other assistants,
ask them to read [skills/SOP.md](skills/SOP.md) and start at the step that
matches your project.

## Architecture

Every layer runs the same pipeline: the Method commits candidates, X and Y are
evaluated in parallel, X is projected back as feedback, and retention compares
by Y at the end. Layers nest through a parent's **trusted Evaluator** — scoring
an outer candidate means running a whole inner LayerRun under it — and the
parent sees only what the edge policy grants.

The diagrams and the full explanation are in the documentation:
[Core concepts](docs/source_en/get-started/core-concepts.md) and
[Nested layers](docs/source_en/guides/nested-layers.md).

### Package layout

```text
recurva/
  types.py     LayerDefinition, Candidate/Commit, EvaluationRecord, feedback presets,
               objectives, retention, Budget/Limit, NestingPolicy, Executor, results
  runtime.py   Experiment and LayerRun scheduling: Step loop, paired X/Y evaluation,
               shared execution, child runs, budgets, interrupt and resume
  sdk.py       StepContext / RunContext / EvalContext facades (visibility by shape),
               model access (await ctx.chat, ctx.sync_model for worker threads)
  store.py     content-addressed objects and the append-only events.jsonl
  journal.py   rebuilds run state from the event log (resume, child reuse)
  budget.py    hierarchical ledger: hard / soft / observe limits, subtree accounting
  models.py    OpenAI-compatible provider and a fake provider for tests
  report.py    run tree, live progress, curves (CSV/HTML), usage by source, latency
  tensorboard.py  export of the event log to TensorBoard (metric groups, layer basics, DIY)
recipes/             reusable RSI algorithm patterns (single-layer search, test-time
                     adaptation, accumulation, meta-optimization), documented in Chinese
examples/harness2/   Harness² on WorkBuddy-Bench Office: a real two-layer experiment
examples/harness2/plus/  P1 and P2 variants of the Office example
examples/harvey/     Harness² on Harvey LAB with separate offline grading
tests/               core runtime tests
recipes/tests/       checks for the four reusable patterns
examples/*/tests/    offline tests for each benchmark and its variants
skills/              developer guides for building on Recurva with a coding assistant
docs/source_en/      the documentation site (make docs)
```

## Setup and checks

Use Python 3.12 or newer. Dependencies are pinned in `uv.lock`. The bootstrap
installs pinned `uv`, a managed Python and the project under `.tools/`,
`.python/` and `.venv/` inside the repository:

```bash
bash scripts/bootstrap.sh
make check          # ruff format + lint, mypy, pytest
```

To install the core package from a checkout, run `python -m pip install .`
in a virtual environment. The optional `uv build` command creates a source
distribution and wheel locally. The wheel contains only `recurva/` and its
package metadata. Use a checkout for the examples, recipes and skills.

`examples/harness2` additionally needs Docker, the WorkBuddy-Bench data and an
OpenAI-compatible endpoint in `.env` (`LLM_BASE_URL`, `LLM_API_KEY`); see its
[README](examples/harness2/README.md).

## Enforcement and limits

Visibility (Methods never see their own Y; parents see only what the edge
policy grants) is enforced by the shape of the in-process API. That is
advisory: code in the same process can bypass it. Enforced isolation of
untrusted candidate code is future work. Durability is that of the local
filesystem; the event log is append-only and every state change is recorded
before it is relied upon on resume.

## License

Recurva is licensed under the [Apache License, Version 2.0](LICENSE).
The [third-party notices](THIRD_PARTY_NOTICES.md) cover the Harness² code
in the examples.
