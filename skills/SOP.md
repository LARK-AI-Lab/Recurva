# Recurva SOP

You are helping someone build an RSI algorithm on this runtime. Work through
the nodes in order. **Each node has a gate; do not move on until it passes.**
Gates exist because every one of them has been violated here at real cost.

## How to run this procedure

1. Find out where the user already is. Someone with working code does not need
   node 1; someone with a finished run needs only node 7. Ask, or read their
   files, rather than starting at 1 by default.
2. Load the skill for that node and follow it.
3. State the gate out loud before declaring a node done, and show the evidence
   that it passed.
4. If a gate fails, go back a node. Do not work around it.

Start node 1 with the [recipe guide](../docs/source_en/recipes/index.md)
or [its Chinese counterpart](../recipes/README.md). Run repository commands
from the checkout root with the project's Python environment active.

## The nodes

### 1 — Frame the algorithm → [`01-frame-algorithm`](01-frame-algorithm/SKILL.md)

Decide what each layer optimizes, which of the four recipe patterns fits, what
X and Y are, and who consumes Y.

**Gate:** identify X, Y, the consumer of each declared Y and the supported
claim. If no one will use a score, remove that Y or specify its use. For a
layer without Y, mark its output unverified and describe how to assess it
independently.

### 2 — Define the layer → [`02-define-layer`](02-define-layer/SKILL.md)

Write the `LayerDefinition`: targets, suites, objective, retention, controls,
budget; and `inner` + `NestingPolicy` if there are two layers.

**Gate:** `definition.validate()` passes, and for every field you left at its
default you can say why the default is right. Defaults that bite: `max_steps=1`,
`retention=retain_best`, `feedback=feedback_full`, `observe` excludes `"y"`.

### 3 — Implement → [`03-implement`](03-implement/SKILL.md)

Write the Method, the Evaluators, and an Executor if one execution feeds both X
and Y.

**Gate:** trace every Method input to its source and check that this layer's
Y stays sealed. Review feedback, artifacts, child permissions and side channels.
With X fixed, changing only Y must leave deterministic proposals unchanged.

### 4 — Smoke run → [`04-smoke-run`](04-smoke-run/SKILL.md)

Run at toy scale with deterministic evaluators and `FakeProvider`. Read the
event log. Interrupt and resume.

**Gate:** the run tree is the shape you intended, costs are attributed to the
sources you expect, and a resumed run does not redo finished work.

### 5 — Design the experiment → [`05-design-experiment`](05-design-experiment/SKILL.md)

Choose splits, a baseline, and how many repeats. Measure the noise floor before
committing compute.

**Gate:** you have a number for the measurement noise, and your repeat count is
justified against it.

### 6 — Scale up → [`06-scale-up`](06-scale-up/SKILL.md)

Declare budgets, set concurrency, make the run survive interruption and
provider failure.

**Gate:** a hard budget is declared on every dimension that can run away, and
you have resumed the real run at least once on purpose.

### 7 — Analyze → [`07-analyze`](07-analyze/SKILL.md)

Read the event log into intervals, check whether your Y predicted anything, and
write a claim you can defend.

**Gate:** every headline number carries an interval, and the claim is no
stronger than the interval allows.

## Two rules that outrank everything above

**X is what the Method sees; Y is sealed from it.** This is the whole
discipline. Every other rule here is downstream of it.

**The event log is the record.** Generate reports from it. Use CSV for metric
points and `eval.finished` cases or per-repeat summaries for paired estimates.
Keep the analysis script alongside the run configuration.
