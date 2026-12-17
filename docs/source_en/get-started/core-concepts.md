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
| the same instance the layer just worked on | performance on this instance |
| **held-out** instances the layer never touched | performance on the independent sample |

Choose the evaluation tasks to match the claim. If a validation score guides
selection, keep a separate test split for the final assessment.

## Who consumes Y

Decide who will use each declared Y. An accumulation layer may omit Y
and publish an unverified library for later evaluation.

| Consumer | When | How you write it |
|---|---|---|
| You, plus this layer's retention | the outermost layer — an implicit "layer zero" that is not a `LayerRun` | set `y=`, `objective_y=`, `retention=`; read Y in the report and the log |
| A parent layer's trusted Evaluator | the parent scores its own candidates by what a child achieved | the edge sets `NestingPolicy(observe=frozenset({"status", "retained", "y"}))`; the parent reads it from `ctx.children.run(...)` |
| A retention policy at the boundary | the parent's Method must not see Y, but something must still choose | the child's `retention=` uses Y; the parent observes only `"retained"` |

```{warning}
A parent consuming a child's Y does **not** turn that Y into the parent's own.
To compare improvement strategies, give the parent its own Y, sealed from
its Method. Test any selected winner against the baseline on fresh tasks.
See the [meta-optimization](../recipes/meta-optimization.md)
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

  objective_x (optional) / objective_y (required with Y): reduce metrics
```

`objective_y` is **required** whenever you declare a `y` suite, because
retention compares candidates by it. The optional `objective_x` is computed
at the end for reporting. Early stopping via `stop_when` reads X feedback
views directly.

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

X and Y are scheduled together when a candidate is committed. The Method
does not wait directly for Y, though Y can occupy shared evaluation slots.
Retention runs at the end of a successful run with Y.

## Nesting

Layers nest. An outer layer declares an inner one and calls it from its
**trusted Evaluator**: scoring an outer candidate means running a whole inner
`LayerRun` under it.

What crosses the boundary is controlled by one object, `NestingPolicy`: `mutate`
says what the parent may change about the child, `observe` says what comes back.
**`observe` excludes `"y"` by default** — the child's sealed score does not leak
upward unless you say so.

Review the edge permissions alongside shared files and any other channels
outside the API. See [Nested layers](../guides/nested-layers.md).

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
