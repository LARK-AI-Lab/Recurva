---
name: rsi-dev
description: Use when designing, implementing, running or analyzing a Recurva experiment in this checkout.
---

# Recurva development

This repo ships its development procedure as skills. Do not improvise an
approach; follow the one that is written down.

**Read [`skills/SOP.md`](../../../skills/SOP.md) now**, then work from it.

It defines seven nodes, each with a gate that must pass before moving on:

1. Frame the algorithm — `skills/01-frame-algorithm/SKILL.md`
2. Define the layer — `skills/02-define-layer/SKILL.md`
3. Implement — `skills/03-implement/SKILL.md`
4. Smoke run — `skills/04-smoke-run/SKILL.md`
5. Design the experiment — `skills/05-design-experiment/SKILL.md`
6. Scale up — `skills/06-scale-up/SKILL.md`
7. Analyze — `skills/07-analyze/SKILL.md`

## Before you start

Work out where the user already is and enter at that node. Someone with
working code does not need node 1; someone holding a finished run needs
node 7. Ask, or read their files. Starting at node 1 by default wastes
their time.

## Two rules that hold at every node

**X is what the Method sees; Y is sealed from it.** The runtime does not
enforce this — it only withholds the obvious paths. Leaks through diagnostics,
metadata, shared files and over-wide `observe` sets are yours to prevent.

**The event log is the record.** Generate reports from it; never transcribe
numbers by hand.

## Reference material

- [Recipe selection](../../../docs/source_en/recipes/index.md) and
  [the recipe README](../../../recipes/README.md)
- [Quick start](../../../README.md) and [API reference](../../../docs/source_en/guides/api-reference.md)
- [`examples/harness2/`](../../../examples/harness2/) — a real two-layer
  experiment with a live LLM.
- [Observability](../../../docs/source_en/guides/observability.md) — inspect a
  run and export its metrics.

Run `make check` for changes to this repository. For a separate project,
run its own lint, type and test commands against its source tree.
