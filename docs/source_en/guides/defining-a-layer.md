# Defining a layer

A `LayerDefinition` is the contract your Method and Evaluators have to satisfy.
Write it before the implementation. This template assumes the application
supplies `MyMethod`, `Rollout` and `Grade`.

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
    budget=Budget({"cost_usd": Limit(50.0), "model_calls": Limit(1000)}),
)
layer.validate()
```

For the dollar limit, supply [provider prices](models.md) and check the pilot's
recorded costs. Every field is listed in the [API reference](api-reference.md). This page is
about the ones that go wrong.

## What validate() actually checks

Use a non-empty, path-safe layer name, a Method factory, positive
`max_steps` and `eval_concurrency`, and an `objective_y` whenever you declare
Y. Validation follows each `InnerLayer` recursively and rejects cycles,
invalid edge permissions and invalid limits. You still need to check that
the defaults fit your design.

## The defaults that bite

| Field | Default | Why it bites |
|---|---|---|
| `controls.max_steps` | `1` | A loop that runs once. Almost never what you want, and it fails silently — you get a result, just not a search. |
| `retention` | `retain_best` | Keeps the best Y. If your algorithm does its own selection, this **overrides** it. Use `retain_none`. |
| `feedback` | `feedback_full` | Hands the Method metrics, cases, diagnostics and artifact references of every X suite. If your design is score-blind, an X suite carrying metrics will leak them straight through. |
| `controls.await_x` | `True` | Each step waits for the previous candidates' X. Set `False` only if your Method genuinely does not read feedback. |
| `controls.eval_concurrency` | `4` | Fine for toys. See [Budgets](budgets.md) for real runs. |
| `NestingPolicy.observe` | `{"status", "retained", "cost"}` | **Y is not included.** A parent that needs a child's Y must ask for it explicitly. |

Walk this table every time you write a definition. For each default you keep,
be able to say why it is right for your algorithm.

## Targets

`targets` is what the layer optimizes. Plain values are snapshotted for you:

```python
from recurva import TreeValue

targets = {
    "x": 0,
    "harness": TreeValue({"system.md": "...", "skills/a.md": "..."}),
}
```

Plain dictionaries become JSON. For file trees use `TreeValue` at declaration
time and `ctx.put_tree(files)` for proposals. Read the starting files with
`ctx.read_tree_text(ctx.targets.base("harness"))`.

A `mutation_boundary` callback receives the base and proposed `Snapshot`
references. Bind the experiment's store to inspect their contents.

```python
def no_deletions(store):
    def check(before, after):
        if after.kind != "tree":
            return "expected a file tree"
        missing = set(store.read_tree(before)) - set(store.read_tree(after))
        return f"removed {sorted(missing)}" if missing else None

    return check
```

Pass `mutation_boundary={"harness": no_deletions(exp.store)}` when building
the layer for `exp`. For a read-only target, simply compare the snapshots.

## Objectives

`objective_y` is mandatory with a `y` suite because retention compares by it:

```python
primary_metric("reward")                      # the only suite
primary_metric("reward", suite="heldout")     # a named suite
```

If X or Y declares several suites, its `primary_metric` must name one with
`suite=`. Validation checks the choice before running any evaluations.
The optional `objective_x` summarizes X for reporting at the end of the run.
Expose any early stopping signal in the X feedback policy.

## Stopping

```python
Controls(
    max_steps=20,
    stop_when=lambda views: any(
        v.payload["trace"]["metrics"].get("pass") for v in views if not v.failed
    ),
)
```

`stop_when` reads **X views only** — it cannot see Y, by construction. A Method
can also stop itself by returning `Commit(..., stop=True)` or `Abort(reason,
stop=True)`.

## Params

`params` are run-scoped knobs, readable as `ctx.params`. They matter mostly for
nesting: a parent may override a child's `params` (when the edge's `mutate`
allows it), which is how [meta-optimization](../recipes/meta-optimization.md)
passes a candidate hyper-parameter down.

## Next

- [Writing a Method](methods.md)
- [Writing Evaluators](evaluators.md)
- [Nested layers](nested-layers.md) if you have two
