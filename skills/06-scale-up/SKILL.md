---
name: rsi-scale-up
description: Node 6 of the Recurva SOP. Take a verified layer to a real run — budgets, concurrency, model providers, interruption and resume, and the operational record.
---

# Scale up

The algorithm works at toy scale. What changes now is that runs last for days,
cost money, and fail in the middle.

## Budgets are the only hard limit

There are no framework timeouts. Nothing stops a run except a budget you
declared or a signal you send.

```python
budget=Budget({
    "cost_usd":     Limit(200.0, "hard"),     # cancels that subtree
    "model_calls":  Limit(50_000, "soft"),    # warns
    "wall_seconds": Limit(72 * 3600, "observe"),
})
```

Declare a `hard` limit on every dimension that can run away — in practice
`cost_usd` and `child_runs`. A hard limit cancels only the subtree that
exceeded it, so a per-edge budget on `NestingPolicy` contains one runaway child
without killing the experiment.

Usage accumulates up the tree: the root's cost includes every descendant.

## Concurrency

`Controls(eval_concurrency=N)` bounds concurrent evaluations within a layer.
With `await_x=True` each step still waits for the previous candidates' X, so
the real parallelism is across candidates and across sibling children, not
across steps.

Choose N to match the limiting resource, such as the number of available
containers or the rate limit of the model endpoint.

## Providers

```python
from recurva import OpenAIProvider, load_dotenv

load_dotenv()                      # .env is gitignored; never commit keys
provider = OpenAIProvider.from_env("gpt-4o-mini")                 # LLM_BASE_URL / LLM_API_KEY
backup   = OpenAIProvider.from_env("gpt-4o-mini", prefix="BACKUP")  # BACKUP_LLM_*
exp = Experiment(root, models={"default": provider, "judge": backup})
```

The provider already retries transport errors with backoff, separates the
first-byte timeout from the mid-stream idle timeout, and counts attempts into
the usage event. Before a long run, check `retry_wait_s` and `attempts` in the
report after an hour: a high attempt count early is an endpoint problem that
will not fix itself.

If you need provider behaviour the built-in does not have, subclass
`OpenAIProvider` and reuse `read_sse_stream` / `set_read_timeout` rather than
reimplementing stream handling. `examples/harvey/key_provider.py` does this for
multi-key rotation.

**Streaming usage.** Gateways commonly attach a zero placeholder `usage` to
content frames and the real numbers only to the terminal frame. The runtime
accepts usage only from that terminal frame for this reason. If a new endpoint
reports zero tokens, that is the first thing to check.

## Interrupt and resume

```bash
# SIGINT or SIGTERM: shutdown hooks run, the run tree is cancelled and recorded
kill -TERM <pid>
```

```python
await Experiment(root).run(layer, resume=True)
```

Resume continues each run after its last committed step. Finished children are
reused by their deterministic key; interrupted ones resume. **Failed children
are also reused, not retried** — if a child ended in a failed terminal state,
resuming returns that state. To retry it you must change its key (for example
its label) or start a fresh working copy.

Resume the real run on purpose, once, early, while it is cheap to discover
that a key is unstable.

## Operational record

Long runs accumulate decisions. Keep them in the experiment's README as you
go, not afterwards:

- which commit the run started from, and whether both arms share it
- the model, endpoint and any mid-run switch
- every rerun, with the reason — infrastructure failure or a real retry
- the rule for distinguishing a verified service outage from a task timeout

Decide that rule before the first failure, or you will decide it in a way that
favours your hypothesis.

## Watching a run

```bash
.venv/bin/python -m recurva.report <exp>            # tree, usage, latency
.venv/bin/python -m recurva.tensorboard <exp> --follow
```

`--follow` appends as the log grows, so curves update live. `usage_cumulative/*`
against your budget is the one to keep on screen.

## Gate

A hard budget on every runaway dimension; you have resumed the real run at
least once deliberately and confirmed finished work was reused; the
operational rules are written down before you need them.
