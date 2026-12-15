# Harvey LAB

A second real experiment: score-blind two-level Harness² on the **Harvey Legal
Agent Benchmark**, with a paired base-versus-improved comparison across 24 practice
areas.

See `examples/harvey/README.md` for setup and commands, and
`examples/harvey/TEST100.md` for run notes and recovery procedures.

## Shape

| | |
|---|---|
| **outer** `harvey-stream` | one practice area, tasks in fixed order; carries state and a per-area experience library forward |
| **inner** `harvey-task` | `base` arm: one step, always the initial harness. `h2-rear-k1` arm: up to three steps — base, parallel invariant/domain proposals, then aggregate |
| **execution** | each stage runs the pinned external Harvey LAB agent inside a Podman container; the editable surface is `system_prompt.md` and `skills/**` |
| **scoring** | entirely offline, after the run; the online run is score-blind (`y={}`, `retain_none`) |

The score-blindness is enforced structurally: a `no_scores` guard in the planner
keeps any score or rubric field out of the online state. The run writes a
`sealed.json` at the end, and grading happens separately.

## What is interesting about it

**A real external agent as the executor.** The agent is not ours and runs in its
own environment; `lab_executor.py` bridges it to `ctx.chat`, and `lab_worker.py`
runs inside the container. If you need to drive an external agent from this
runtime, that pair is the pattern to copy.

**A custom provider.** `key_provider.py` rotates multiple API keys with
cooldowns and backoff, built by subclassing `OpenAIProvider` and reusing
`read_sse_stream` / `set_read_timeout`. `strict_stream_provider.py` adds
frame-level validation of streaming usage. Both are worth reading before you
write your own — see [Models and providers](../guides/models.md).

**Paired comparison as the design.** Both arms run on the same 100 tasks in the
same order, so the comparison is paired rather than between-groups.

## Running it

Run `uv sync --extra harvey` to install the Python helper dependency.
You also need Podman, a separate project checkout containing
`downstreams/tasks/src/gear_tasks/harvey/`, the Harvey LAB source, and task
data. The default profile in `run_with_key.py` also loads the upstream
Harness² source. See `examples/harvey/README.md` for paths and configuration.

```{note}
The recovery and monitoring scripts used during the original run were
one-off operational tooling and are not shipped. The coordinator keeps ordinary
resume: it skips sealed arms and resumes intact ones. Runs that ended in a
failed terminal state are not resumed in place — see
[Interrupt and resume](../guides/resume.md).
```
