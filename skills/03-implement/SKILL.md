---
name: 03-implement
description: Use when implementing Recurva Methods, Evaluators or shared Executors and auditing Y visibility.
---

# Implement

## Method

Follow [Writing a Method](../../docs/source_en/guides/methods.md) and the
[context reference](../../docs/source_en/guides/api-reference.md).
Use public operations such as `ctx.step`, `ctx.candidates()`, target and
parameter reads, model calls and authorized child runs. Check every input's
origin.

- Handle `v.failed` and missing suites before reading a feedback payload.
- Use `TreeValue` for initial file trees and `ctx.put_tree` for proposals.
- Give candidates stable role names, keep values in metadata and mark at
  most one main candidate per commit.
- Implement `state()` and `load_state()` for mutable state that cannot be
  reconstructed on resume. Publish results that depend on the last feedback
  in `finalize(ctx)`.

## Evaluators and Executor

Use the [shared execution example](../../docs/source_en/guides/evaluators.md).
An Executor returns JSON-compatible data, optionally with nested `Snapshot`
references. Each suite reads `await ctx.execution()` and discloses its own
fields. Set `objective_y` for the sealed suites.

Use `await ctx.chat(...)` on the event loop and `ctx.sync_model()` in worker
threads. Report extra resources with a distinct dimension, for example
`ctx.usage({"judge_calls": 1}, source="judge")` for an external judge.
The runtime already charges `steps`, `evaluations` and `child_runs`.

## Audit the boundary

Trace each read through feedback, artifact references, metadata, parameters
and child permissions. Check for scores in shared files or globals and for
score-dependent costs visible through `ctx.remaining_budget()`. A Y context
cannot unseal usage.

## Gate

Show that the Method has no path to its own Y. Hold X fixed and change Y
in a deterministic test. The proposals must match. Run `make check` for
repository code, or the standalone project's own checks.
