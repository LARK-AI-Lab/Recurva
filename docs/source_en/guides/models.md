# Models and providers

Model access is declared on the `Experiment` and reached through the context.
Every call is charged and budget-checked as it happens.

```python
from recurva import Experiment, OpenAIProvider, load_dotenv

load_dotenv()                                              # reads .env
exp = Experiment(
    "runs/tune",
    models={
        "default": OpenAIProvider.from_env("gpt-4o-mini"),
        "judge":   OpenAIProvider.from_env("gpt-4o", prefix="JUDGE"),
    },
)
```

`from_env(model, *, prefix="")` reads `LLM_BASE_URL` and `LLM_API_KEY`, or
`<PREFIX>_LLM_BASE_URL` / `<PREFIX>_LLM_API_KEY` when a prefix is given. That is
how you point a judge at a different endpoint, or keep a backup ready.

```{warning}
`.env` holds credentials and is git-ignored. Never commit it, and never print
its values into a log or a report.
```

## Calling a model

On the event loop, from a Method or an Evaluator:

```python
reply = await ctx.chat(
    [{"role": "user", "content": prompt}],
    model="judge",          # defaults to "default"
    temperature=0.2,        # passed through to the endpoint
)
reply.message, reply.usage, reply.finish_reason, reply.latency_s, reply.attempts
```

From a worker thread — a synchronous agent loop that cannot await:

```python
model = ctx.sync_model("default")
reply = model.chat([{"role": "user", "content": prompt}])
```

Both charge the ledger. Inside a Y evaluator both are sealed by default; pass
`sealed=False` to override, deliberately.

## Testing without an endpoint

```python
from recurva import FakeProvider

fake = FakeProvider(lambda messages, kwargs: "a canned reply")
exp = Experiment("/tmp/smoke", models={"default": fake})
```

`respond` receives `(messages, kwargs)` and returns a string or a message
mapping, so you can script a whole conversation deterministically. Use this for
every smoke run — see [the development workflow](../development/workflow.md).

## What the provider already handles

- **Retries with backoff** on transport errors, HTTP 5xx and the retryable 4xx.
  Attempt counts, waiting time and time lost to failed attempts all land in the
  usage event, so the [report](observability.md) can show them.
- **Two timeouts**, separately: a long one for the first byte and a shorter idle
  timeout once the stream is flowing.
- **Streaming**, assembled back into one non-streaming payload.

Before settling in for a long run, read `attempts` and `retry_wait_s` in the
report after an hour. A high attempt count early is an endpoint problem that
will not fix itself.

## Streaming usage, and why it is strict

Usage is taken **only** from the terminal stream frame — the one with empty
`choices`, after a `finish_reason`.

This is not pedantry. Gateways routinely attach a zero placeholder `usage` to
content frames and send the real numbers only at the end. Accepting the
placeholder would bill the call at zero, silently. If a new endpoint reports
zero tokens, check this first.

## Writing your own provider

Implement `ModelProvider`, or subclass `OpenAIProvider` and reuse the stream
handling rather than reimplementing it:

```python
from recurva.models import OpenAIProvider, read_sse_stream, set_read_timeout
```

Both helpers are public for exactly this purpose.
`examples/harvey/key_provider.py` uses them for multi-key rotation with
cooldowns; `examples/harvey/strict_stream_provider.py` adds frame-level
validation.

## Next

- [Budgets and limits](budgets.md) — bounding what all this costs
- [Observability](observability.md) — latency, retries and cost in the report
