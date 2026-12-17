---
name: 01-frame-algorithm
description: Use when framing a Recurva algorithm, its X and Y signals or the claim each layer can support.
---

# Frame the algorithm

Nothing here is code. The output is four sentences and a chosen pattern. People
skip this node and then discover at analysis time that their result cannot
support any claim.

## Read first

Read the [recipe guide](../../docs/source_en/recipes/index.md) or
[the recipe README](../../recipes/README.md).

## The four questions

Answer each in one sentence, written down.

**1. What does each layer optimize?**
Name the `targets`. "The layer optimizes a prompt" is too vague — say
`targets={"system_prompt": ...}`. If you have two layers, say what each one
optimizes and why the outer one is not just a loop around the inner one.

**2. What is X?**
X is everything the Method is allowed to see: trajectories, deliverables,
per-case outcomes, process statistics. X may legitimately contain **no scores
at all** — Harness² works that way, and the inner layer judges only from
evidence. Having an X suite does not mean having an X metric.

**3. What is Y?**
Y is the evaluation sealed from this layer's Method. Decide now whether it is
measured on the *same* instance the layer just worked on, or on *held-out*
instances. This choice determines what you can claim, and it is the single
most consequential decision in this node.

**4. Who consumes Y?**
Name a use outside the proposing Method for each declared Y. Common examples follow.

| Consumer | How |
|---|---|
| The developer, plus this layer's retention | set `y=`, `objective_y=`, `retention=` |
| A parent layer's trusted Evaluator | the edge sets `NestingPolicy(observe=frozenset({"status", "retained", "y"}))` |
| A retention policy at the boundary | child's `retention=` uses Y; parent sees only `observe={"retained"}` |

Remove unused Y suites. A layer can explicitly omit Y and produce an
unverified artifact, as in accumulation.

## Pick the pattern

| Pattern | Layers | Evidence |
|---|---|---|
| [`single_layer_search`](../../recipes/single_layer_search/) | 1 | Compare candidates on validation cases |
| [`test_time_adaptation`](../../recipes/test_time_adaptation/) | 1 | Measure performance on this instance |
| [`accumulation`](../../recipes/accumulation/) | 2 | Outer library grows, benefit unverified |
| [`meta_optimization`](../../recipes/meta_optimization/) | 2 | Compare improvement strategies on validation tasks |

Run the one you pick before writing your own; each takes seconds and needs no
model or docker:

```bash
python -m recipes.single_layer_search.recipe --out runs/r1
python -m recurva.report runs/r1
```

Harness² uses `test_time_adaptation` inside `accumulation`. In
[`examples/harness2/plus`](../../examples/harness2/plus/), P1 adds child
validation scores and P2 uses them to filter lessons. Neither variant
searches over outer strategies or has its own outer Y. See
[`meta_optimization`](../../recipes/meta_optimization/) for that pattern.

## Traps

**"Two layers" does not mean "recursive".** If the outer layer only sequences
tasks and files away what the inner one produced, it accumulates; it does not
optimize. That is a legitimate design — `accumulation` — but its result is
unverified, and the write-up must say so.

**Match the evaluation to the claim.** Same-task Y tells you how the
candidate performed on the task it just worked on. For generalization,
evaluate it on independent tasks that did not guide selection.

**Check the number of candidates.** With only one candidate at the final
selection step, the selection rule cannot change the outcome. Increase the
candidate count before comparing selection strategies.

## Gate

Identify X, Y, who uses each declared Y and the supported claim. For a layer
without Y, name the output, mark it unverified and explain how to
evaluate its effect independently.
