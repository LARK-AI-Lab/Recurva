# The development workflow

The repository ships its own procedure as agent-readable skills, in `skills/`.
Seven nodes from framing an algorithm to reporting a defensible result, each
with a **gate** that has to pass before the next.

```bash
# In Claude Code
/rsi-dev

# Any other agent
read skills/SOP.md and walk me through it
```

`skills/SOP.md` is the spine; each node is a `SKILL.md` beside it. This page
summarises them so you know what you are entering.

## The seven nodes

| # | Node | Gate |
|---|---|---|
| 1 | **Frame the algorithm** — what each layer optimizes, which recipe pattern, what X and Y are | Name X, each declared Y and its consumer, and the supported claim. Mark layers without Y as unverified |
| 2 | **Define the layer** — write the `LayerDefinition` | `validate()` passes, and you can justify every default you left in place |
| 3 | **Implement** — Method, Evaluators, Executor | Trace all Method inputs to authorized sources. Confirm that changing only this layer's Y leaves deterministic proposals unchanged |
| 4 | **Smoke run** — toy scale, `FakeProvider` | The run tree is the shape you intended, costs are attributed correctly, and a resume reuses finished work |
| 5 | **Design the experiment** — splits, baseline, repeats | You have a **measured** number for the noise, and your repeat count is justified against it |
| 6 | **Scale up** — budgets, concurrency, failure | A hard budget on every runaway dimension, and you have resumed the real run once deliberately |
| 7 | **Analyze** — intervals, predictive validity | Every headline number carries an interval, and the claim is no stronger than the interval allows |

Nodes 1–4 are the development loop; 5–7 are the experiment.

```{warning}
Run a short pilot before scaling up. Check how much repeated evaluations
vary and choose the repeat count to match the effect you hope to detect.
```

## Two rules that outrank the rest

**X is what the Method sees; Y is sealed from it.** Everything else follows.
The runtime withholds the obvious paths and nothing more; leaks through
diagnostics, metadata, shared files and an over-wide `observe` are yours to
prevent.

**The event log is the record.** Generate reports from it. Never transcribe a
number by hand.

## Entering at the right node

Work out where you already are. Someone with working code does not need node 1;
someone holding a finished run needs node 7. The skills say this to the agent
too, so it should ask rather than start at the beginning.
