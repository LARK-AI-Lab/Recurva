# Feedback, objectives and retention

Three small policies decide what your Method learns and what survives the run.
All three are plain callables, so replacing one is a one-line change.

## Feedback: what X becomes

An X record is not handed to the Method as-is. A `FeedbackPolicy` projects it:

```python
FeedbackPolicy = Callable[[CommittedCandidate, Mapping[str, EvaluationRecord]], dict]
```

Two presets ship:

| Preset | Payload |
|---|---|
| `feedback_full` (default) | `metrics`, `cases` and `diagnostics` of **every** X suite |
| `feedback_metrics` | per-suite metric vectors only |

```{warning}
`feedback_full` is the default and it is generous. If your algorithm is meant
to be score-blind, and your X suite computes a metric for your own curves, that
metric reaches the Method. Either drop it from `metrics`, or write a policy
that withholds it.
```

A custom policy is ordinary code:

```python
def evidence_only(candidate, x):
    """Trajectories and deliverables; never the numbers."""
    return {name: {"diagnostics": r.diagnostics, "cases": list(r.cases)}
            for name, r in x.items()}

layer = LayerDefinition(..., feedback=evidence_only)
```

The projection is published as a `feedback.released` event, so you can always
read back exactly what the Method was given.

## Objectives: metrics to a number

```python
Objective = Callable[[Mapping[str, EvaluationRecord]], float | None]
primary_metric("reward")                    # from the only suite
primary_metric("reward", suite="heldout")   # from a named one
```

`objective_y` is **required** when you declare `y`, because retention compares
by it. `objective_x` is optional — it exists for curves and for `stop_when`.

Returning `None` means "not comparable"; `retain_best` skips such candidates.

## Retention: what survives

```python
RetentionPolicy = Callable[[Sequence[Scored], float | None], list[str]]
```

Retention runs **once, at the end of the run**, over every candidate with its Y
objective. It writes `RunResult.retained` and `retained_targets`.

| Policy | Behaviour |
|---|---|
| `retain_best` (default) | keep the single best Y objective, if it beats the baseline |
| `retain_none` | keep nothing; Y is still computed and sealed |

`retain_none` is the right choice whenever the algorithm\'s own selection must
stand — a score-blind design, or one where a human decides. Y is still measured
and still visible to you; it just does not override the algorithm.

A custom policy is again ordinary code:

```python
def keep_top_three(scored, baseline):
    ranked = sorted((s for s in scored if s.objective is not None),
                    key=lambda s: s.objective, reverse=True)
    return [s.candidate.id for s in ranked[:3]]
```

```{note}
Retention does not feed back into the run — nothing is restarted from the
retained candidate. It records a conclusion. What happens next is the caller\'s
decision, and across a nesting edge the parent sees it only if the policy grants
`"retained"`.
```

## How they fit together

```text
candidate committed
   ├─ X suites ──→ feedback policy ──→ view ──→ Method (next step)
   │                 └─ objective_x (optional) ──→ curve, stop_when
   └─ Y suites ──→ sealed ──→ objective_y ──→ retention ──→ RunResult.retained
                                └──────────────→ you, the report, the curves
```

## Next

- [Budgets and limits](budgets.md)
- [Observability](observability.md) — where these numbers show up
