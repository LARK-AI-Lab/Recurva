# Nested layers

An outer layer nests an inner one through its **trusted Evaluator**: scoring an
outer candidate means running a whole inner `LayerRun` under it.

Parent and child are the same kind of thing. Both are complete layers with
their own Method, suites, budget and event stream. The only asymmetry is the
edge between them.

```{mermaid}
flowchart LR
    subgraph P["parent LayerRun"]
        PM["Method"]
        PE["Evaluator"]
    end
    SDK["ctx.children.run(name, targets=, params=, label=)"]
    RC["run_child<br/>authorize - key - reuse or create"]
    subgraph C["child LayerRun"]
        CM["Method"]
        CE["Evaluator"]
    end
    PROJ["project(result, observe)"]

    PM -->|"method-step"| SDK
    PE -->|"trusted-evaluation"| SDK
    SDK --> RC
    RC -->|create and drive| C
    C -->|RunResult| PROJ
    PROJ -->|ChildView| SDK
```

## Declaring the edge

```python
from recurva import Budget, InnerLayer, LayerDefinition, Limit, NestingPolicy

outer = LayerDefinition(
    name="meta",
    targets={"step_size": 1.0},
    method=MetaMethod,
    inner={"task": InnerLayer(
        definition=task_layer,
        policy=NestingPolicy(
            observe=frozenset({"status", "retained", "cost"}),
            mutate=frozenset({"params"}),
            budget=Budget({"cost_usd": Limit(5.0, "hard")}),
        ),
    )},
    ...
)
```

| `NestingPolicy` field | Controls |
|---|---|
| `mutate` | what the parent may override: `targets`, `params` |
| `observe` | what comes back: `status`, `retained`, `x`, `y`, `steps`, `cost`, `outputs` |
| `budget` | extra limits applied to each child on this edge |

Narrow both. The edge is the only channel between layers, which makes it the
only place you have to inspect to know what a parent can learn — and an
over-wide `observe` is invisible at runtime.

```{important}
**`observe` excludes `"y"` by default.** The P2 variant of the
[Office example](../examples/harness2.md#variants) enables it so the parent
can use the child's validation scores to filter lessons.
```

## Calling the child

From a trusted Evaluator (the usual case):

```python
class Episode:
    async def evaluate(self, cand, ctx):
        step_size = ctx.read_json(cand.targets["step_size"])
        child = await ctx.children.run("task", params={"step_size": step_size},
                                       label=f"step={cand.step}")
        return EvaluationRecord(metrics={"inner": child["objective_y"]})
```

A Method may also call one, from `ctx.children`. The two are recorded with
different kinds — `trusted-evaluation` and `method-step` — so the log always
says which.

Run several concurrently with `await ctx.children.gather(*calls)`.

You get back a **`ChildView`**: `run_id`, `layer`, and `fields` holding exactly
what `observe` granted. You never get the child\'s `LayerRun`.

## What happens on a call

1. Check the inner layer is declared and the overrides are within `mutate`;
   otherwise `PermissionError`.
2. Compute a **deterministic key** from parent, kind, origin, label and layer.
3. If a child with that key already finished — only possible on resume — reuse
   it, emit `child.reused`, and restore its usage into the parent\'s ledger.
4. Otherwise charge one `child_runs` and create the child, with its own ledger
   and merged limits.
5. Project the result through `observe` and return it.

When the parent finishes or is cancelled, unfinished children are cancelled.

## Verifying across the edge

A parent consuming a child\'s Y does **not** acquire a Y of its own. To claim
that the parent improved — that it found a better *improvement process* — it
needs its own Y, sealed from its own Method, which usually means running the
whole child process on held-out tasks. That is
[meta-optimization](../recipes/meta-optimization.md).

## Limits of the isolation

Visibility is enforced by the shape of the API, not by a sandbox: parent and
child run in the same process. Enforced isolation of untrusted candidate code
is future work.

On resume, a child that ended **failed** is reused in that state rather than
retried. To retry it, change its key — a different `label` — or start a fresh
working copy.

## Next

- [Interrupt and resume](resume.md)
- [accumulation](../recipes/accumulation.md) and
  [meta-optimization](../recipes/meta-optimization.md) — the two nested patterns
