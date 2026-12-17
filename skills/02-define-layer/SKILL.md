---
name: 02-define-layer
description: Use when declaring Recurva layers, evaluation policies or parent and child permissions.
---

# Define the layer

Turn node 1's four sentences into a `LayerDefinition`. Write the definition
before the implementation: it is the contract the Method and Evaluators have
to satisfy.

## Declare the layer

Use [Defining a layer](../../docs/source_en/guides/defining-a-layer.md)
and the [API reference](../../docs/source_en/guides/api-reference.md).

- Identify each target. Plain mappings become JSON. Wrap file trees in
  `TreeValue` and define mutation checks where needed.
- Supply a Method factory. Name the X and Y suites, choose the X feedback
  policy and define `objective_y` whenever Y is present. With several suites,
  specify the suite explicitly in `primary_metric`.
- Set `max_steps` deliberately. The default is one. Check whether each step
  needs the previous X feedback (`await_x=True`). `stop_when` receives
  X views. The optional `objective_x` is computed at the end.
- Run `definition.validate()`. It also checks nested `InnerLayer` definitions,
  cycles, policy permissions and limits. Review the defaults separately.

## Audit visibility and selection

The default `feedback_full` exposes X metrics, cases, diagnostics and artifact
references. Audit all four. Choose `retain_none` for score-blind selection.
The default `retain_best` keeps the highest comparable Y with `baseline=None`.
To require improvement, evaluate the base and use the
[strict comparison example](../../docs/source_en/guides/feedback-and-retention.md).

## Check nested layers and budgets

Follow [Nested layers](../../docs/source_en/guides/nested-layers.md) to
restrict `mutate` and `observe`. The default grants status, retained results
and cost. Explain any explicit grant of `"y"`, including how you prevent
the child from seeing its own scores.

Set the parent's `child_runs` limit for new start attempts in its subtree.
A blocked attempt counts. For a
per-child cap, use an edge budget such as
`Budget({"evaluations": Limit(40)})`. See [Budgets](../../docs/source_en/guides/budgets.md)
and calibrate limits in node 6.

## Gate

`definition.validate()` passes, and for every field left at its default you can
say why the default is right. Record the visibility and selection decisions.
