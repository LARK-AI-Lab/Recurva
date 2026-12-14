# Budgets and limits

**Budgets are the only hard limits in the runtime.** There are no framework
timeouts. Nothing stops a run except a limit you declared or a signal you sent.

```python
from recurva import Budget, Limit

budget = Budget({
    "cost_usd":     Limit(200.0, "hard"),      # cancel that subtree
    "model_calls":  Limit(50_000, "soft"),     # warn and carry on
    "wall_seconds": Limit(72 * 3600, "observe"),  # record only
})
```

## Dimensions

| Dimension | Charged when |
|---|---|
| `input_tokens`, `output_tokens`, `model_calls` | every model call, as it happens |
| `cost_usd` | model calls, when the provider has a price |
| `wall_seconds` | measured, not accumulated |
| `evaluations` | each X or Y evaluation |
| `child_runs` | each inner-layer call |
| `steps` | each step |

You may also charge your own:

```python
ctx.usage({"docker_minutes": 3.5}, source="rollout")
```

## Modes

| Mode | Effect |
|---|---|
| `hard` | cancels **that subtree** — the offending child, not the whole experiment |
| `soft` | emits a warning, keeps going |
| `observe` | records only |

That subtree scoping is the useful part: a per-edge budget contains one runaway
child without killing an experiment that has been running for two days.

## Where a budget can go

```python
LayerDefinition(..., budget=Budget({...}))                       # this layer
NestingPolicy(..., budget=Budget({"child_runs": Limit(1, "hard")}))  # per child on this edge
```

A child\'s effective limits are its own merged with the edge\'s, by dimension,
with the edge applied last. Usage accumulates **up** the tree: the root\'s cost
includes every descendant.

Read what is left from inside a Method:

```python
remaining = ctx.remaining_budget()     # {"cost_usd": 148.2, ...}
```

## Concurrency

```python
Controls(eval_concurrency=16)
```

This bounds concurrent evaluations within one layer. With `await_x=True` the
real parallelism is across candidates and sibling children, not across steps.

Set concurrency according to the slowest downstream resource, such as the
model endpoint or the container pool.

## Practical advice

Declare a `hard` limit on every dimension that can run away. In practice that
means `cost_usd` and `child_runs`; a bug in a Method that calls an inner layer
in a loop will otherwise run until you notice.

Set the numbers from a measured small run rather than a guess. Run three steps,
read `usage by source` in the [report](observability.md), multiply.

## Next

- [Interrupt and resume](resume.md) — the other way a long run ends
- [Models and providers](models.md) — where most of the cost comes from
