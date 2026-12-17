# Feedback, objectives and retention

Three small policies decide what your Method learns and what survives the run.
All three are plain callables, so replacing one is a one-line change.

## Feedback: what X becomes

An X record is not handed to the Method as-is. A `FeedbackPolicy` projects it:

```python
FeedbackPolicy = Callable[[CommittedCandidate, Mapping[str, EvaluationRecord]], Mapping[str, Any]]
```

Two presets ship:

| Preset | Payload |
|---|---|
| `feedback_full` (default) | `metrics`, `cases`, `diagnostics` and `artifacts` (snapshot references) of **every** X suite |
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
    return {name: {"trace": r.diagnostics.get("trace")} for name, r in x.items()}
```

Pass `feedback=evidence_only` to your layer and audit the trace itself for scores.

The projection is published as a `feedback.released` event, so you can always
read back exactly what the Method was given.

## Objectives: metrics to a number

```python
Objective = Callable[[Mapping[str, EvaluationRecord]], float | None]
primary_metric("reward")                    # from the only suite
primary_metric("reward", suite="heldout")   # from a named one
```

`objective_y` is **required** when you declare `y`, because retention compares
by it. The runtime computes `objective_x` at the end for reports and authorized
parents. `stop_when` receives the released X views directly.

With multiple suites on the same channel, specify `suite=` explicitly.
If that suite fails, the objective stays unscored even if another suite succeeds.

Return `None` for an incomparable candidate. The runtime also treats a non-finite
objective as `None`, and `retain_best` skips it. A suite that returns a NaN or
infinite metric produces an `eval.failed` event. Other suites can still succeed.

## Retention: what survives

```python
RetentionPolicy = Callable[[Sequence[Scored], float | None], Sequence[str]]
```

Retention runs once for a layer with Y ending in `completed` or `stopped`.
It writes candidate IDs to `RunResult.retained` and the first retained
candidate's targets to `retained_targets`.

| Policy | Behaviour |
|---|---|
| `retain_best` (default) | keep one candidate with the highest non-missing Y objective |
| `retain_none` | keep nothing; Y is still computed and sealed |

`retain_none` is the right choice whenever the algorithm's own selection must
stand — a score-blind design, or one where a human decides. Y is still measured
and still visible to you; it just does not override the algorithm.

The runtime passes `baseline=None`. A retained candidate can tie or lose to
the starting artifact. To require a strict gain, submit the starting artifact
as a candidate named `center` in step one, as in
[single-layer search](../recipes/single-layer-search.md). Set
`retention=strict_gain` to compare on the same Y suite.

```python
from recurva import retain_best


def strict_gain(scored, baseline):
    start = next((s.objective for s in scored
                  if s.candidate.step == 1 and s.candidate.name == "center"), None)
    return [] if start is None else retain_best(scored, start)
```

```{note}
Retention does not feed back into the run — nothing is restarted from the
retained candidate. It records a conclusion. What happens next is the caller's
decision, and across a nesting edge the parent sees it only if the policy grants
`"retained"`.
```

## How they fit together

```text
candidate committed
   ├─ X suites ──→ feedback policy ──→ view ──→ Method, stop_when
   │                 └─ objective_x (optional) ──→ curve
   └─ Y suites ──→ sealed ──→ objective_y ──→ retention ──→ RunResult.retained
                                └──────────────→ you, the report, the curves
```

## Next

- [Budgets and limits](budgets.md)
- [Observability](observability.md) — where these numbers show up
