# Harvey LAB

This example compares a fixed harness with score-blind, two-level Harness²
on the **Harvey Legal Agent Benchmark** across 24 practice areas.

```{important}
A live run needs external task code, data, a LAB checkout, the arm spec and
Podman. The repository includes synthetic offline tests. See
the [Harvey setup guide](https://github.com/LARK-AI-Lab/Recurva/blob/main/examples/harvey/README.md)
for the required checkouts and paths.
```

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

## Integration

**External execution.** `lab_executor.py` starts `lab_worker.py` as a host
subprocess. The worker invokes the LAB actor in Podman and forwards model
calls to `ctx.chat` over standard input and output.

**A custom provider.** `key_provider.py` rotates multiple API keys with
cooldowns and backoff, built by subclassing `OpenAIProvider` and reusing
`read_sse_stream` / `set_read_timeout`. `strict_stream_provider.py` adds
frame-level validation of streaming usage. Both are worth reading before you
write your own — see [Models and providers](../guides/models.md).

**Paired comparison.** Both arms run on the same 100 tasks in the same order.
The report keeps missing grades separate from confirmed task failures.

## Running it

Run `uv sync --locked --extra harvey` to install the Python helper dependency.
You also need Podman, a separate project checkout containing
`downstreams/tasks/src/gear_tasks/harvey/`, the Harvey LAB source, and task
data. The default profile in `run_with_key.py` also loads the upstream
Harness² source. See `examples/harvey/README.md` for paths and configuration.

```{note}
The coordinator skips sealed arms and resumes intact ones. Runs that ended in a
failed terminal state are not resumed in place — see
[Interrupt and resume](../guides/resume.md).
```
