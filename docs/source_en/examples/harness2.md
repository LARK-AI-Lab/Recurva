# Harness² on WorkBuddy-Bench Office

A faithful reproduction of **Harness²** on a real benchmark with a live LLM and
docker. This is the reference for what a complete two-layer experiment looks
like on this runtime.

Source: `examples/harness2/`. Its README (Chinese) is the full operational
account; this page is the orientation.

## What Harness² optimizes

The **harness** around an agent — system prompt, tool guidance, skills, scripts
— never the model weights. Two levels of recursion:

| Level | What it does |
|---|---|
| **inner** (task-level) | on one task: run a base, propose improvements from two complementary angles, compose them into a new harness, reflect into one transferable lesson |
| **outer** (harnessing-level) | process a domain\'s tasks in order; each adopted harness and lesson enters that domain\'s library, which later tasks read |

The two proposers are deliberately complementary: one changes *how the agent
works* (procedure, tool use, final checks), the other changes *what a
practitioner knows* (what a deliverable should look like, which sources are
authoritative). They read identical evidence.

```{important}
Harness² makes **no decision using a ground-truth score**. Proposing, composing,
selecting and reflecting all run on trajectories and deliverables alone. Scores
are assigned afterwards by a judge. That constraint is the design.
```

## How it maps onto Recurva

| Harness² | Here |
|---|---|
| outer, domain stream | a layer whose `targets` is the library; Method `DomainStream` |
| inner, per task | a layer whose Method runs the three stages; `retain_none`, because selection is the algorithm\'s |
| outer→inner call | a `trusted-evaluation` child run |
| what the outer layer may see | `NestingPolicy(observe={"status", "outputs", "cost"})` — **not** `"y"` |

The default policy keeps scores hidden from the outer layer. This example
combines [test-time adaptation](../recipes/test-time-adaptation.md) with
[accumulation](../recipes/accumulation.md).

## Variants

The two variants share the same implementation and task splits. P1 adds a
sealed validation suite. P2 also allows the outer evaluator to read the
child's Y records and use them when deciding which lessons enter the library.

## Running it

See `examples/harness2/README.md` for setup, commands, and the file index.
The offline tests need no model endpoint or benchmark checkout. A live run
requires Docker, WorkBuddy-Bench Office and a model with tool calling.
