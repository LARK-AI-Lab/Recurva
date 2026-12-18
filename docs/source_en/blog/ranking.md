---
orphan: true
order: 2
category: Meta-optimization
chart: ranking
summary: A threshold search favors a larger step on training tasks. The held-out tasks tell a different story.
---

# When the ranking reverses

Suppose we want to improve a search algorithm. We could start by asking a small
question: should it take a larger first step, or a smaller one?

In Recurva's [meta-optimization recipe](../recipes/meta-optimization.md), the
inner loop searches for a classification threshold. The outer loop tries
different settings for that search. Instead of scoring a setting directly,
an evaluator runs a fresh inner search on each task.

## Two settings, two rankings

At step two, the outer loop tries increasing and decreasing the initial step
size. These are the mean accuracies of the resulting searches in the
deterministic example:

| Setting | Training tasks (X) | Held-out tasks (Y) |
| --- | ---: | ---: |
| `s2:grow` | 99% | 95% |
| `s2:shrink` | 96% | 100% |

The larger step wins on the four training tasks. The smaller step wins on the
two validation tasks. The outer method can use the first column to design its
next proposals. The second column stays hidden from it.

That separation also explains a small surprise in the final report. A later
candidate, `s3:shrink`, reaches the same 100% on validation. The retention
policy checks coverage, then breaks ties in commit order. The earlier
`s2:shrink` survives.

## Reproduce the comparison

After [installation](../get-started/installation.md), run these commands
from the repository root with a fresh output directory:

```bash
python -m recipes.meta_optimization.recipe --out runs/meta
python -m recurva.report runs/meta
```

Look for `outer X`, `outer Y*`, and the retained candidate. These numbers
describe a toy problem. Validation helped choose the winner, so testing
whether it actually generalizes requires new tasks and a matched budget.

[Explore nested layers](../guides/nested-layers.md) or
[read the recipe source](https://github.com/LARK-AI-Lab/Recurva/blob/main/recipes/meta_optimization/recipe.py).
