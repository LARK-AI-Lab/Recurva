# Defining a layer

A `LayerDefinition` is the contract your Method and Evaluators have to satisfy.
Write it before the implementation.

```python
from recurva import Budget, Controls, LayerDefinition, Limit, primary_metric, retain_none

layer = LayerDefinition(
    name="tune",
    targets={"prompt": "You are a helpful assistant."},
    method=MyMethod,
    x={"trace": Rollout()},
    y={"heldout": Grade()},
    objective_y=primary_metric("reward"),
    retention=retain_none,
    controls=Controls(max_steps=20, eval_concurrency=8),
    budget=Budget({"cost_usd": Limit(50.0, "hard")}),
)
layer.validate()
```

Every field is listed in the [API reference](api-reference.md). This page is
about the ones that go wrong.

## What validate() actually checks

Only four things: a non-empty `name`, a `method`, `objective_y` whenever `y` is
non-empty, and `max_steps >= 1`. Everything else is a default that will be
accepted silently.

## The defaults that bite

| Field | Default | Why it bites |
|---|---|---|
| `controls.max_steps` | `1` | A loop that runs once. Almost never what you want, and it fails silently — you get a result, just not a search. |
| `retention` | `retain_best` | Keeps the best Y. If your algorithm does its own selection, this **overrides** it. Use `retain_none`. |
| `feedback` | `feedback_full` | Hands the Method metrics, cases **and** diagnostics of every X suite. If your design is score-blind, an X suite carrying metrics will leak them straight through. |
| `controls.await_x` | `True` | Each step waits for the previous candidates\' X. Set `False` only if your Method genuinely does not read feedback. |
| `controls.eval_concurrency` | `4` | Fine for toys. See [Budgets](budgets.md) for real runs. |
| `NestingPolicy.observe` | `{"status", "retained", "cost"}` | **Y is not included.** A parent that needs a child\'s Y must ask for it explicitly. |

Walk this table every time you write a definition. For each default you keep,
be able to say why it is right for your algorithm.

## Targets

`targets` is what the layer optimizes. Plain values are snapshotted for you:

```python
targets={"x": 0}                                      # JSON
targets={"harness": {"system.md": "...", "skills/a.md": "..."}}   # a file tree
```

Inside a Method, read the starting value with `ctx.targets.base("x")` and
propose a new one with `ctx.put_json(...)` or `ctx.put_tree(...)`.

`mutation_boundary` lets you reject an illegal edit per target. The callable
receives `(before, after)` and returns a reason string to reject, or `None` to
allow:

```python
def no_deletions(before, after):
    missing = set(read(before)) - set(read(after))
    return f"removed {sorted(missing)}" if missing else None

layer = LayerDefinition(..., mutation_boundary={"harness": no_deletions})
```

## Objectives

`objective_y` is mandatory with a `y` suite because retention compares by it:

```python
primary_metric("reward")                      # the only suite
primary_metric("reward", suite="heldout")     # a named suite
```

`objective_x` is optional. Set it only if you want an X curve or an X-based
`stop_when`.

## Stopping

```python
Controls(
    max_steps=20,
    stop_when=lambda views: any(v.payload["trace"]["metrics"]["pass"] for v in views),
)
```

`stop_when` reads **X views only** — it cannot see Y, by construction. A Method
can also stop itself by returning `Commit(..., stop=True)` or `Abort(reason,
stop=True)`.

## Params

`params` are run-scoped knobs, readable as `ctx.params`. They matter mostly for
nesting: a parent may override a child\'s `params` (when the edge\'s `mutate`
allows it), which is how [meta-optimization](../recipes/meta-optimization.md)
passes a candidate hyper-parameter down.

## Next

- [Writing a Method](methods.md)
- [Writing Evaluators](evaluators.md)
- [Nested layers](nested-layers.md) if you have two
