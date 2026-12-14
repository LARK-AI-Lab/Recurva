# Recipes: choosing a pattern

`recipes/` in the repository holds **benchmark-independent algorithm patterns**.
Each is a runnable minimal template using a deterministic toy task, so you can
see the shape before committing to your own problem.

```bash
.venv/bin/python -m recipes.single_layer_search.recipe --out /tmp/r1
.venv/bin/python -m recurva.report /tmp/r1
```

Seconds each. No model, no docker.

## The four patterns

| Pattern | Layers | X | Y | Who consumes Y | Verified improvement? |
|---|---|---|---|---|---|
| [single-layer search](single-layer-search.md) | 1 | scores and per-case feedback on training cases | held-out cases | you, and `retain_best` | **Yes** — Y is held out |
| [test-time adaptation](test-time-adaptation.md) | 1 | execution evidence on the same instance, **no scores** | the same instance, sealed | you, as an oracle; `retain_none` | No — only that this instance improved |
| [accumulation](accumulation.md) | 2 | outer: what the inner layer produced | outer: none | — | Outer layer: **no** (unverified) |
| [meta-optimization](meta-optimization.md) | 2 | outer: inner Y on **training** tasks, granted by the edge | outer: inner effect on **held-out** tasks, sealed | you, and outer `retain_best` | **Yes** — verifies a better improvement *process* |

## How to choose

**Does your improvement need to generalize?** If yes you need a held-out Y:
single-layer search, or meta-optimization at the outer layer. If you only care
that one instance ends up solved, test-time adaptation is enough — but say so
in your write-up.

**Is the outer layer optimizing, or accumulating?** If it compares candidates
and needs to show which is better, that is meta-optimization. If it only banks
what the inner layer produced for later use, that is accumulation, and its
result is unverified. Both are legitimate; the difference belongs in your claim,
not in your code.

**Can one execution produce both X and Y?** An agent rollout usually yields a
trajectory *and* a gradable artifact. Share it with
`LayerDefinition(execute=...)` rather than running twice — test-time adaptation
demonstrates this.

**Should scores take part in selection?** If your algorithm must judge without
them — as Harness² does — set `retention=retain_none`. Y is still computed and
sealed; it simply does not override the algorithm.

## Composition

The [Office example](../examples/harness2.md) uses test-time adaptation
inside accumulation. Its P2 variant also filters new entries using the
child's validation scores.

## Conventions

Every recipe provides `definitions(...) -> LayerDefinition` and a `main()` with
an `--out` argument. The toy tasks are deterministic. Parts you would replace
with a real task are marked `# 替换` in the source.

```{note}
The recipe READMEs in the repository are written in Chinese and go deeper than
these pages, particularly on the X/Y methodology. These pages are the English
summary; `recipes/README.md` remains the canonical source.
```
