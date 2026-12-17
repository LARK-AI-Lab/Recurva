# Build on Recurva with a coding assistant

Use these seven skills when developing your own algorithm with Recurva.
Start with the step that matches your work. The guides live in the source
checkout and can be read directly or followed by a coding assistant.

## Entering

In Claude Code, one line is enough — `.claude/skills/rsi-dev/` forwards here:

```
/rsi-dev
```

With any other agent, point it at the spine:

```
read skills/SOP.md and walk me through it
```

Both land in the same place: [`SOP.md`](SOP.md), which routes to one skill per
node and tells the agent when a node is finished.

## The seven nodes

| # | Node | Skill | You leave with |
|---|------|-------|----------------|
| 1 | Frame the algorithm | [`01-frame-algorithm`](01-frame-algorithm/SKILL.md) | Which layer optimizes what, which recipe pattern, what X and Y are, who consumes Y |
| 2 | Define the layer | [`02-define-layer`](02-define-layer/SKILL.md) | A `LayerDefinition` that passes `validate()`, plus the nesting edge if there are two layers |
| 3 | Implement | [`03-implement`](03-implement/SKILL.md) | Method, Evaluators and (optionally) an Executor, with no Y→X leak |
| 4 | Smoke run | [`04-smoke-run`](04-smoke-run/SKILL.md) | A toy-scale run whose event log, run tree and resume all check out |
| 5 | Design the experiment | [`05-design-experiment`](05-design-experiment/SKILL.md) | Splits, a baseline, a repeat count justified by measured noise |
| 6 | Scale up | [`06-scale-up`](06-scale-up/SKILL.md) | Budgets, concurrency and a run that survives interruption |
| 7 | Analyze | [`07-analyze`](07-analyze/SKILL.md) | Intervals rather than point estimates, and an honest claim |

Steps 1–4 cover development. Steps 5–7 help you plan, run and analyze an
experiment. Use step 5 to estimate cost and measurement noise before scaling up.

## Reference material

The seven directories contain individual skills. `SOP.md` is their shared
workflow guide. The Claude Code entry point loads it on demand. Run the
commands from a source checkout with its Python environment active. For a
standalone project, use that project's test and lint commands.

- [Recipe selection](../docs/source_en/recipes/index.md) and
  [the Chinese guide](../recipes/README.md) explain the four patterns.
- [Quick start](../README.md) and [API reference](../docs/source_en/guides/api-reference.md)
- [Layer definitions](../docs/source_en/guides/defining-a-layer.md),
  [Methods](../docs/source_en/guides/methods.md),
  [Evaluators](../docs/source_en/guides/evaluators.md) and
  [nesting](../docs/source_en/guides/nested-layers.md)
- [Models](../docs/source_en/guides/models.md),
  [budgets](../docs/source_en/guides/budgets.md) and
  [resume](../docs/source_en/guides/resume.md)
- [`examples/harness2/`](../examples/harness2/) — a full two-layer experiment
  against a real benchmark with a live LLM.
- [Observability](../docs/source_en/guides/observability.md) — inspect events
  and export metrics from your own run.

If a skill and the code disagree, the code is right; please fix the skill.
