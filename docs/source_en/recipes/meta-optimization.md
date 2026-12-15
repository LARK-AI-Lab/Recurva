# meta_optimization

The outer layer optimizes **how the inner layer improves** — search
hyper-parameters, the proposal strategy, the improver\'s prompt, the library.
Evaluating an outer candidate means **running a whole fresh inner improvement
process** with it and seeing what the inner layer delivers.

Both layers have their own X and Y, so the outer layer\'s improvement can itself
be verified.

```bash
.venv/bin/python -m recipes.meta_optimization.recipe --out /tmp/meta
```

## Reading the results

At step two, the outer loop tries a larger and a smaller initial step size
for the inner threshold search. Each score averages accuracy across tasks.

| Setting | Training accuracy (`outer X`) | Held-out accuracy (`outer Y*`) |
| --- | ---: | ---: |
| `s2:grow` | 99% | 95% |
| `s2:shrink` | 96% | 100% |

The ranking reverses on held-out tasks. The search uses only `outer X` to
propose new settings. At the end, `retain_best` uses `outer Y*` to keep
`s2:shrink`.

## The shape

| | |
|---|---|
| **outer targets** | the meta-artifact: hyper-parameters, prompts, strategy |
| **outer X** | the inner layer\'s Y on **training** tasks, granted by the edge |
| **outer Y** | the same candidate\'s inner effect on **held-out** tasks, sealed from the outer Method |
| **inner** | a complete improvement run per outer candidate |
| **retention** | outer `retain_best` |
| **Claim** | **verified**: this is a better improvement process |

## The edge does the work

The outer Evaluator reads the inner layer\'s sealed score, which requires
granting it explicitly:

```python
inner={"task": InnerLayer(
    definition=task_layer,
    policy=NestingPolicy(
        observe=frozenset({"status", "retained", "cost", "y"}),   # "y" granted
        mutate=frozenset({"params"}),                             # pass the candidate down
    ),
)}
```

```{important}
Granting `"y"` on the edge does **not** give the outer layer a Y of its own. It
gives its *Evaluator* a number to score outer candidates with — that is outer
**X**. For the outer layer to claim a verified improvement it needs its own
sealed Y: the same candidate\'s inner effect measured on held-out tasks, which
the outer Method never sees.
```

This distinction is the one people get wrong most often. See
[Core concepts](../get-started/core-concepts.md#who-consumes-y).

## When to use it

When the thing you want to improve is the improver: tuning an RSI algorithm,
comparing proposal strategies, searching over prompts for a self-improvement
loop. It is the only pattern here that lets you say "this way of improving is
better" with evidence.

## What it costs

Every outer candidate triggers a full inner run, so cost multiplies:
`outer_candidates × outer_steps × inner_cost`. Budget the edge:

```python
policy=NestingPolicy(..., budget=Budget({"evaluations": Limit(40, "hard")}))
```

The recipe declares exactly this. In a real experiment the dimension is usually
`cost_usd`.

A hard limit on an edge cancels only that child, not the experiment. See
[Budgets](../guides/budgets.md).

## What to watch

- Inner noise propagates. A noisy inner process makes outer candidates
  indistinguishable — measure the inner noise floor before trusting an outer
  ranking.
- Winner's curse: picking the best of *K* noisy candidates overstates its value
  by roughly `σ√(2 ln K)`. Re-measure the winner.

## Next

- [Nested layers](../guides/nested-layers.md) — the mechanics
