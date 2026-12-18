# Harness² on WorkBuddy-Bench Office

This example runs **Harness²** on WorkBuddy-Bench Office with Docker and a
tool-calling model.

## What Harness² optimizes

The **harness** around an agent — system prompt, tool guidance, skills, scripts
— never the model weights. Two levels of recursion:

| Level | What it does |
|---|---|
| **inner** (task-level) | on one task: run a base, propose improvements from two complementary angles, compose them into a new harness, reflect into one transferable lesson |
| **outer** (domain-level) | process tasks in order; carry each accepted lesson and its harness forward in the domain library |

The two proposers are deliberately complementary: one changes *how the agent
works* (procedure, tool use, final checks), the other changes *what a
practitioner knows* (what a deliverable should look like, which sources are
authoritative). They read identical evidence.

```{important}
The inner method never sees benchmark scores. It proposes, composes, selects
and reflects using trajectories and deliverables. Only P2 uses validation
scores in the outer layer.
```

## How it maps onto Recurva

| Harness² | Here |
|---|---|
| outer, domain stream | a layer whose `targets` is the library; Method `DomainStream` |
| inner, per task | a three-stage method with `retain_none`; the method selects its own candidate |
| outer→inner call | a `trusted-evaluation` child run |
| what the outer layer may see | `NestingPolicy(observe={"status", "outputs", "cost"})` — **not** `"y"` |

The default policy keeps scores hidden from the outer layer. This example
combines [test-time adaptation](../recipes/test-time-adaptation.md) with
[accumulation](../recipes/accumulation.md).

## Variants

The two variants share the same implementation and task splits. P1 adds a
sealed validation suite. P2 also allows the outer evaluator to read the
child's Y metrics. It admits a lesson only when the adopted harness and all
baselines have complete validation scores and it beats the best baseline.
Both variants accumulate lessons without an outer Y or strategy search.

## Running it

See the [WorkBuddy setup and commands](https://github.com/LARK-AI-Lab/Recurva/blob/main/examples/harness2/README.md).
The offline tests need no model endpoint or benchmark checkout. A live run
requires Docker, WorkBuddy-Bench Office and a model with tool calling.
