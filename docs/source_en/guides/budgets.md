# Budgets and limits

A hard budget stops work when a charge exceeds the declared limit. Work
already in flight may still incur costs. Configure provider timeouts separately.

```python
from recurva import Budget, Limit

budget = Budget({
    "cost_usd":     Limit(200.0, "hard"),      # cancel that subtree
    "model_calls":  Limit(50_000, "hard"),     # independent call limit
    "wall_seconds": Limit(72 * 3600, "observe"),  # record only
})
```

## Dimensions

| Dimension | Charged when |
|---|---|
| `input_tokens`, `output_tokens`, `model_calls` | on receiving provider usage |
| `cost_usd` | model calls, when the provider has a price |
| `wall_seconds` | elapsed for that run since start or resume |
| `evaluations` | each successful X or Y suite return |
| `child_runs` | each attempt to start a new child, before admission |
| `steps` | each step |

A hard `wall_seconds` limit schedules an event-loop timer for each run,
including time spent awaiting work with no new charges. Blocking synchronous
code delays cancellation until it yields control. Resume restarts the clock.
Use external cleanup hooks to stop work outside the event loop.

Set `price` for every paid [provider](models.md) and verify `cost_usd` on
a pilot. The built-in provider requires both token rates for a hard
`cost_usd` limit, including one inherited from an ancestor. The report's
`--price` only estimates historical spend.

Use separate dimensions for your own resources. The runtime counts steps,
evaluations and child runs automatically.

```python
ctx.usage({"docker_minutes": 3.5}, source="rollout")
```

## Modes

| Mode | Effect |
|---|---|
| `hard` | cancels **that subtree** — the offending child, not the whole experiment |
| `soft` | emits a warning, keeps going |
| `observe` | records only |

A charge can exceed both a child and an ancestor limit. Cancellation then
covers the highest over-budget subtree.

## Where a budget can go

Use the parent budget to limit attempts to start descendants. An edge
budget applies separately to each child and covers its own descendants.

The parent charges `child_runs` before starting a new child. With a hard
limit of one, a second attempt brings usage to two and triggers cancellation.
Only the first child starts. To count actual direct starts, count
`run.started` events whose `parent` equals the caller's run ID. Reusing or
resuming a child adds no new start charge.

```python
from recurva import Budget, Limit, NestingPolicy

parent_budget = Budget({"child_runs": Limit(100)})
edge = NestingPolicy(budget=Budget({"evaluations": Limit(40)}))
```

A child's effective limits are its own merged with the edge's, by dimension,
with the edge applied last. Usage accumulates **up** the tree: the root's cost
includes every descendant.

Read what is left from inside a Method:

```python
remaining = ctx.remaining_budget()     # {"cost_usd": 148.2, ...}
```

Balances include sealed charges and reflect the tightest applicable ancestor
limit. For score-blind search, avoid using balances as evidence when the
cost of grading varies with the score.

## Concurrency

```python
Controls(eval_concurrency=16)
```

The limit counts (candidate, role) groups per run. Suites within a group
can run concurrently. X and Y share slots, so Y may delay later X feedback.
Limit shared containers or providers separately across the whole tree.

## Practical advice

Declare a `hard` limit on every dimension that can run away. In practice that
means `cost_usd` and `child_runs`; a bug in a Method that calls an inner layer
in a loop will otherwise run until you notice.

Set the numbers from a measured small run rather than a guess. Run three steps,
read `usage by source` in the [report](observability.md), multiply.

## Next

- [Interrupt and resume](resume.md) — the other way a long run ends
- [Models and providers](models.md) — where most of the cost comes from
