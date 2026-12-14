---
name: rsi-define-layer
description: Node 2 of the Recurva SOP. Write the LayerDefinition — targets, X/Y suites, objective, retention, controls, budget — and the NestingPolicy edge when there are two layers.
---

# Define the layer

Turn node 1's four sentences into a `LayerDefinition`. Write the definition
before the implementation: it is the contract the Method and Evaluators have
to satisfy.

## The fields

```python
LayerDefinition(
    name="climb",                      # required, non-empty
    targets={"x": 0},                  # what this layer optimizes
    method=Climb,                      # a zero-arg factory, required
    x={"calib": Score()},              # suites the Method may see (projected)
    y={"heldout": Score()},            # suites sealed from the Method
    execute=None,                      # one execution shared by X and Y
    feedback=feedback_full,            # how X is projected into views
    objective_x=None,                  # optional: reduce X metrics to a number
    objective_y=primary_metric("score"),  # required whenever y is set
    retention=retain_best,             # what survives the run
    controls=Controls(max_steps=6),
    budget=Budget(),
    params={},                         # run-scoped knobs, overridable by a parent
    inner={},                          # declared child layers
    mutation_boundary={},              # per-target legality check
    goal="",
)
```

`validate()` enforces only four things: a non-empty `name`, a `method`,
`objective_y` whenever `y` is non-empty, and `max_steps >= 1`. Everything else
that can go wrong is a silent default.

## The defaults that bite

| Field | Default | Why it bites |
|---|---|---|
| `controls.max_steps` | `1` | A loop that runs once. Almost never what you want. |
| `retention` | `retain_best` | Keeps the best Y. If your algorithm must do its own selection, this overrides it — use `retain_none`. |
| `feedback` | `feedback_full` | Hands the Method metrics, cases **and** diagnostics of every X suite. If your algorithm is meant to be score-blind, `feedback_full` over an X suite that carries metrics will leak them. |
| `controls.await_x` | `True` | Each step waits for the previous candidates' X. Set `False` only if the Method genuinely does not need it. |
| `controls.eval_concurrency` | `4` | Fine for toys; see node 6 for real runs. |
| `NestingPolicy.observe` | `{"status", "retained", "cost"}` | Y is **not** included. A parent that needs the child's Y must ask for it. |

## Objectives and retention

`objective_y` is mandatory with a `y` suite because retention compares
candidates by it. `primary_metric("score")` picks one metric from the only
suite, or from a named one: `primary_metric("score", suite="heldout")`.

`objective_x` is optional. Set it only if you want an X curve or an X-based
stop condition.

Two retention policies ship:

- `retain_best` — keep the single best Y objective if it beats the baseline.
- `retain_none` — compute and seal Y, retain nothing. This is the right choice
  when the algorithm's own selection must stand, as in a score-blind design.

Retention does not feed back into the run. It writes `RunResult.retained`; what
happens next is the caller's decision.

## Two layers

Declare the child on the parent and give the edge a policy:

```python
inner = {"task": InnerLayer(
    definition=task_layer,
    policy=NestingPolicy(
        observe=frozenset({"status", "retained", "cost"}),  # add "y" only deliberately
        mutate=frozenset({"params"}),                        # tighten from the default
        budget=Budget({"child_runs": Limit(1, "hard")}),     # per child on this edge
    ),
)}
```

`observe` fields: `status`, `retained`, `x`, `y`, `steps`, `cost`, `outputs`.
`mutate`: `targets`, `params`. Narrow both. The edge is the only place where
information crosses layers, so it is the only place you can enforce the
discipline from node 1 — and an over-wide `observe` is invisible at runtime.

Adding `"y"` to `observe` is a real design change, not a convenience: it lets
the parent's Evaluator select on the child's sealed score. That is exactly the
P1→P2 difference in `examples/harness2/plus`, and it is worth an entry in your
notes.

## Budgets

```python
Budget({"cost_usd": Limit(50.0, "hard"), "model_calls": Limit(20_000, "observe")})
```

Modes are `hard` (cancel that subtree), `soft` (warn) and `observe` (record
only). Dimensions in use: `input_tokens`, `output_tokens`, `model_calls`,
`cost_usd`, `wall_seconds`, `evaluations`, `child_runs`, `steps`. Budgets are
the only hard limits in the runtime — there are no framework timeouts.

Leave the real numbers for node 6; declare the shape here.

## Gate

`definition.validate()` passes, and for every field left at its default you can
say why the default is right. Walk the table above explicitly.
