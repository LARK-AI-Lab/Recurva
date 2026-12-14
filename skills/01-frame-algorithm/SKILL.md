---
name: rsi-frame-algorithm
description: Node 1 of the Recurva SOP. Decide what each layer optimizes, pick one of the four recipe patterns, and pin down what X is, what Y is, and who consumes Y, before any code is written.
---

# Frame the algorithm

Nothing here is code. The output is four sentences and a chosen pattern. People
skip this node and then discover at analysis time that their result cannot
support any claim.

## Read first

[`recipes/README.md`](../../recipes/README.md), sections 1–3. It already
answers the questions below in depth; this skill is the checklist, not the
explanation.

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
A layer with a Y needs a consumer outside itself. There are exactly three:

| Consumer | How |
|---|---|
| The developer, plus this layer's retention | set `y=`, `objective_y=`, `retention=` |
| A parent layer's trusted Evaluator | the edge sets `NestingPolicy(observe={..., "y"})` |
| A retention policy at the boundary | child's `retention=` uses Y; parent sees only `observe={"retained"}` |

A layer whose Y has no consumer is measuring something nobody acts on. That is
fine if you say so — but say so.

## Pick the pattern

| Pattern | Layers | Can you claim a verified improvement? |
|---|---|---|
| [`single_layer_search`](../../recipes/single_layer_search/) | 1 | **Yes** — Y is held-out |
| [`test_time_adaptation`](../../recipes/test_time_adaptation/) | 1 | No — only that this instance got better |
| [`accumulation`](../../recipes/accumulation/) | 2 | Outer layer: no (unverified) |
| [`meta_optimization`](../../recipes/meta_optimization/) | 2 | **Yes** — verifies a better *improvement process* |

Run the one you pick before writing your own; each takes seconds and needs no
model or docker:

```bash
.venv/bin/python -m recipes.single_layer_search.recipe --out /tmp/r1
.venv/bin/python -m recurva.report /tmp/r1
```

Most real algorithms are a composition. Harness² is `test_time_adaptation`
inside `accumulation`; replacing the outer layer with `meta_optimization` is
what `examples/harness2/plus` does.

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

State in one sentence each: what X is, what Y is, who reads Y, what claim the
experiment will support. If the fourth sentence is "none", go back to question 3.
