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
from recipes.meta_optimization.recipe import inner_layer
from recurva import Budget, InnerLayer, Limit, NestingPolicy

edge = InnerLayer(
    definition=inner_layer(),
    policy=NestingPolicy(
        observe=frozenset({"status", "retained", "y"}),
        mutate=frozenset({"params"}),
        budget=Budget({"evaluations": Limit(40)}),
    ),
)
```

This example uses the repository's meta-optimization recipe. Its child
retains one candidate by Y. The edge explicitly grants access to that score.

| `NestingPolicy` field | Controls |
|---|---|
| `mutate` | what the parent may override: `targets`, `params` |
| `observe` | what comes back: `status`, `retained`, `x`, `y`, `steps`, `cost`, `outputs` |
| `budget` | extra limits applied to each child on this edge |

Narrow both sets. Grants apply to every caller on this edge, including the
parent Method. Audit what flows back into the child's inputs.

```{important}
**`observe` excludes `"y"` by default.** The P2 variant of the
[Office example](../examples/harness2.md#variants) enables it so the parent
can use the child's validation scores to filter lessons.
```

## Calling the child

From a trusted Evaluator (the usual case):

```python
from recurva import Candidate, Commit, EvaluationRecord, LayerDefinition, primary_metric


class MetaMethod:
    async def step(self, ctx):
        return Commit([Candidate(ctx.targets.all_base())])


class Episode:
    async def evaluate(self, cand, ctx):
        step_size = ctx.read_json(cand.targets["step_size"])
        child = await ctx.children.run(
            "task", params={"task": "a", "initial_step": step_size}, label="a"
        )
        if child["status"] not in {"completed", "stopped"} or not child["retained"]:
            raise RuntimeError("child produced no retained candidate")
        score = child["objective_y"].get(child["retained"][0])
        if score is None:
            raise RuntimeError("missing child objective")
        return EvaluationRecord(metrics={"inner": float(score)})


outer = LayerDefinition(
    name="meta", targets={"step_size": 10.0}, method=MetaMethod,
    inner={"task": edge}, x={"episode": Episode()}, objective_x=primary_metric("inner"),
)
```

`objective_y` maps candidate IDs to scores. This evaluator returns the
retained candidate's scalar as **outer X**. A missing score produces an
`eval.failed` event.

A Method may also call one, from `ctx.children`. The two are recorded with
different kinds — `trusted-evaluation` and `method-step` — so the log always
says which.

Run several concurrently with `await ctx.children.gather(*calls)`.
Results follow input order. If a call raises, the runtime cancels unfinished
siblings and waits for their cleanup before propagating the exception.
A returned child view with status `failed` is still a result. Check its status
when deciding whether to use it.

You get back a **`ChildView`**: `run_id`, `layer`, and `fields` holding exactly
what `observe` granted. You never get the child's `LayerRun`.

## What happens on a call

1. Check the inner layer is declared and the overrides are within `mutate`;
   otherwise `PermissionError`.
2. Compute a **deterministic key** from parent, kind, origin, label and layer.
3. If a child with that key already finished — only possible on resume — reuse
   it and emit `child.reused`. The restored ledger already includes its usage.
4. Resume interrupted children without a new start charge. For a new child,
   charge one `child_runs` attempt to the parent. Start the child only if
   the [budget](budgets.md) permits it.
5. Project the result through `observe` and return it.

When the parent finishes or is cancelled, unfinished children are cancelled.

## Verifying across the edge

Consuming a child's Y gives the parent evidence about the child. To compare
improvement strategies, add a separate outer Y measured on validation tasks.
Then test the selected strategy and baseline on fresh tasks. See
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
