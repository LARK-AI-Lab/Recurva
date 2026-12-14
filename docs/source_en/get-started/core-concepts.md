# Core concepts

Five ideas carry the whole runtime. The first two are the ones worth your
attention; the rest follow from them.

## X and Y

Every evaluation in Recurva is one of two kinds.

**X** is what the Method may see. The runtime projects it into a *feedback view*
and hands it back, so the algorithm can decide what to try next.

**Y** is sealed from the Method. It exists for you, for retention, and — across
a nesting edge, when explicitly authorized — for a parent layer.

The separation is the point. An algorithm that can read its own evaluation
optimizes the evaluation. Keeping Y out of the Method's reach is what makes a
measured improvement mean anything.

```{important}
The runtime enforces this **by the shape of the API**: the context handed to a
Method has no path to a Y record. That is advisory, not a sandbox. Code in the
same process can defeat it — by writing a score into a shared file, by putting
a grade in an X suite's `diagnostics`, or by passing a child's Y down through
`params`. Preventing that is your job, not the runtime's.
```

### Having X does not mean having an X score

An X suite may return **no metrics at all** — only trajectories, deliverables
and process statistics. The inner layer of Harness² works exactly this way: it
judges purely from evidence and never sees a number. Do not add an X metric
because it feels incomplete; add it only if your Method uses it.

### Same-task Y and held-out Y

When you choose what Y measures, you choose what you will be able to claim.

| Y measured on | You can claim |
|---|---|
| the same instance the layer just worked on | this instance got better |
| **held-out** instances the layer never touched | the improvement generalizes |

Choose the evaluation tasks to match the claim. If a validation score guides
selection, keep a separate test split for the final assessment.

## Who consumes Y

A layer that produces Y needs a consumer *outside* itself. There are exactly
three, and a layer whose Y has none is measuring something nobody acts on:

| Consumer | When | How you write it |
|---|---|---|
| You, plus this layer's retention | the outermost layer — an implicit "layer zero" that is not a `LayerRun` | set `y=`, `objective_y=`, `retention=`; read Y in the report and the log |
| A parent layer's trusted Evaluator | the parent scores its own candidates by what a child achieved | the edge sets `NestingPolicy(observe={..., "y"})`; the parent reads it from `ctx.children.run(...)` |
| A retention policy at the boundary | the parent's Method must not see Y, but something must still choose | the child's `retention=` uses Y; the parent observes only `"retained"` |

```{warning}
A parent consuming a child's Y does **not** turn that Y into the parent's own.
For the parent to claim a verified improvement it needs its own Y, sealed from
its own Method — usually "run the whole child improvement process on held-out
tasks". That is the [meta-optimization](../recipes/meta-optimization.md)
pattern.
```

## What an evaluation returns

Metrics and feedback are two parallel parts of one record, not alternatives:

```text
X / Y suite (Evaluator) ──→ EvaluationRecord
                              ├─ metrics       the metric vector; may be empty
                              ├─ cases         per-case results
                              ├─ diagnostics   trajectories, rendered output, reasons
                              └─ artifacts     snapshots

  X: the feedback policy projects the record into a view ──→ Method
  Y: the whole record is sealed ──→ you / retention / an authorized parent

  objective_x / objective_y: optionally reduce metrics to one number
```

`objective_y` is **required** whenever you declare a `y` suite, because
retention compares candidates by it. `objective_x` is optional — set it only if
you want an X curve or an X-based stop condition.

## A layer and its step loop

A `LayerDefinition` declares what is optimized (`targets`), who proposes
(`method`), and how it is measured (`x`, `y`). Running one produces a
`LayerRun`, which repeats this until a stop condition fires:

```{mermaid}
flowchart LR
    M["Method.step<br/>reads X feedback"]
    C["commit<br/>freeze candidates"]
    E["Executor (optional)<br/>run once, share the result"]
    X["X evaluation"]
    Y["Y evaluation<br/>sealed"]
    F["feedback policy"]
    R["retention<br/>at the end of the run"]

    M -->|Commit| C
    C --> X
    C --> Y
    C -.-> E
    E -.-> X
    E -.-> Y
    X --> F
    F -->|view for the next step| M
    Y --> R
```

X and Y are scheduled together as soon as a candidate is committed. Y never
blocks the Method. Retention runs once, at the end.

## Nesting

Layers nest. An outer layer declares an inner one and calls it from its
**trusted Evaluator**: scoring an outer candidate means running a whole inner
`LayerRun` under it.

What crosses the boundary is controlled by one object, `NestingPolicy`: `mutate`
says what the parent may change about the child, `observe` says what comes back.
**`observe` excludes `"y"` by default** — the child's sealed score does not leak
upward unless you say so.

This is the only channel between layers, which makes it the only place you have
to look to know what a parent can learn. See
[Nested layers](../guides/nested-layers.md).

## The event log

Every run writes an append-only `events.jsonl` plus a content-addressed object
store. Nothing else is authoritative: the report, the curves and resume are all
*renderings* of that log.

Two consequences worth internalising:

- **Resume works by replay.** Finished children are reused by a deterministic
  key rather than re-run.
- **Never transcribe results by hand.** Generate reports from the log, so
  re-running the analysis reproduces every number. See
  [Observability](../guides/observability.md).

## Next

- [Defining a layer](../guides/defining-a-layer.md) — turn these concepts into a
  `LayerDefinition`.
- [Recipes](../recipes/index.md) — four patterns, and how to pick one.
