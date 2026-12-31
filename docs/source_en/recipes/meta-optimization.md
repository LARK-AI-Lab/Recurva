# meta_optimization

The outer layer optimizes **how the inner layer improves** — search
hyper-parameters, the proposal strategy, the improver's prompt, the library.
Evaluating an outer candidate means **running a whole fresh inner improvement
process** with it and seeing what the inner layer delivers.

Both layers have their own X and Y. The outer Y ranks strategies on
validation tasks. To assess a general improvement, compare the winner and
baseline on independent test tasks under matched budgets.

```bash
python -m recipes.meta_optimization.recipe --out runs/meta
```

## Reading the results

At step two, the outer loop tries a larger and a smaller initial step size
for the inner threshold search. Each score averages accuracy across tasks.

| Setting | Training accuracy (`outer X`) | Held-out accuracy (`outer Y*`) |
| --- | ---: | ---: |
| `s2:grow` | 99% | 95% |
| `s2:shrink` | 96% | 100% |

The ranking reverses on held-out tasks. The search uses only `outer X` to
propose new settings. Step three halves the search radius. Its smaller
setting also scores 100% on validation tasks. After checking coverage, `retain_complete` delegates to
`retain_best`, which keeps the earlier `s2:shrink` on a tie.

### Checking the winner on new tasks

Tasks `e` and `f` helped select `s2:shrink` through `retain_best`, even though
`MetaSearch` never saw their scores. For a separate test, freeze the winning
`initial_step` and `decay` and compare them with the inner defaults (`10.0`, `0.5`).
On each new task, start both searches at threshold `50.0` and give them the
same cases and three steps (seven proposals each). Report the difference in
delivered accuracy for each pair. For the reasoning behind matching the search
budgets, see [Wang et al., §6.3](https://wkqdzkd.github.io/Awesome-Reliable-Self-Evolving-Agents/Diving_into_Reliable_Self-Evolving_Agents_A_Survey.pdf#page=45).

## The shape

| | |
|---|---|
| **outer targets** | the meta-artifact: hyper-parameters, prompts, strategy |
| **outer X** | the inner layer's Y on **training** tasks, granted by the edge |
| **outer Y** | the same candidate's inner effect on **held-out** tasks, sealed from the outer Method |
| **inner** | a complete improvement run per outer candidate and task |
| **retention** | `retain_complete` checks every outer Y before calling `retain_best` |
| **Claim** | compare improvement processes on the validation tasks |

## The edge does the work

The outer Evaluator reads the inner layer's sealed score, which requires
granting it explicitly:

```python
from recipes.meta_optimization.recipe import definitions

edge = definitions().inner["inner"]
assert "y" in edge.policy.observe
assert "params" in edge.policy.mutate
```

```{important}
The edge grants access to child Y. The parent evaluates each strategy on
training tasks for outer X and on separate validation tasks for outer Y.
The evaluator sets the task ID and accepts only `initial_step` and `decay`
from the strategy. Only training results reach the outer Method. Ties on X
follow commit order at both layers.
```

This distinction is the one people get wrong most often. See
[Core concepts](../get-started/core-concepts.md#who-consumes-y).

## When to use it

When the thing you want to improve is the improver: tuning an RSI algorithm,
comparing proposal strategies, searching over prompts for a self-improvement
loop. Measure the selected strategy again on fresh tasks.

## What it costs

Multiply the total number of outer candidates by the tasks per candidate
and the average inner run cost. This recipe proposes 4 + 2 + 2 candidates.
Each runs on four training and two validation tasks, giving 48 child runs.
Each child evaluates seven thresholds on two suites. The outer layer also
runs two suites per candidate, for `48 × 7 × 2 + 8 × 2 = 688` evaluations
when all suites succeed.

The edge budget `Budget({"evaluations": Limit(40, "hard")})` applies to
each child separately. An incomplete or budget-exhausted search cannot
supply a baseline score in place of a retained threshold. The comparison
fails if any task is missing. Add a root budget for aggregate cost. See
[Budgets](../guides/budgets.md).

## What to watch

- Inner noise propagates. A noisy inner process makes outer candidates
  indistinguishable — measure the inner noise floor before trusting an outer
  ranking.
- Winner's curse: picking the best of *K* noisy candidates overstates its value
  by roughly `σ√(2 ln K)`. Re-measure the winner.

## Next

- [Nested layers](../guides/nested-layers.md) — the mechanics
