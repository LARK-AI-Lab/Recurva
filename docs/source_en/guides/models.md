# Models and providers

Model access is declared on the `Experiment` and reached through the context.
The context charges the usage returned by the provider. Reconcile charges
against endpoint records, especially for retries and interrupted calls.

```python
from recurva import Experiment, OpenAIProvider, load_dotenv

load_dotenv()                                              # reads .env
exp = Experiment(
    "runs/tune",
    models={
        "default": OpenAIProvider.from_env("gpt-4o-mini"),
        "judge":   OpenAIProvider.from_env("gpt-4o", prefix="JUDGE_"),
    },
)
```

`from_env(model, *, prefix="")` reads `LLM_BASE_URL` and `LLM_API_KEY`, or
`<PREFIX>_LLM_BASE_URL` / `<PREFIX>_LLM_API_KEY` when a prefix is given.
Both `"JUDGE"` and `"JUDGE_"` select `JUDGE_LLM_*`. A second registration
requires explicit selection with `model="judge"`. It provides no automatic
failover.

For a dollar budget, pass `price={"input_tokens": input_rate,
"output_tokens": output_rate}` to **each** paid provider. Use its actual USD
rates per million tokens. Confirm the pilot logs contain `cost_usd` and add
a separate hard call or token limit. Both rates must be finite and
non-negative. Use an explicit zero for a free direction. The built-in
provider can omit prices for token-only accounting. When the run or an
ancestor has a hard `cost_usd` limit, the context rejects an unpriced
`OpenAIProvider` call before sending the request. Custom providers must
report their own `cost_usd` in `ChatResponse.usage`.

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

Y usage is always sealed. A Y evaluator passing `sealed=False` gets
`PermissionError` before dispatch. A trusted X evaluator or Executor can
request `sealed=True`, for example when calling a grader.

## Testing without an endpoint

```python
from recurva import Experiment, FakeProvider

fake = FakeProvider(lambda messages, kwargs: "a canned reply")
exp = Experiment("runs/smoke", models={"default": fake})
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

Check the report's `retried` count and total backoff. Inspect individual
model `usage` events for `attempts` and `retry_wait_s`.

Cancelling a call stops the built-in provider's retry loop, including any
backoff wait. An HTTP request already sent may still complete and incur
charges. Check the provider's records for those calls.

## Token accounting

The stream reader treats EOF before `finish_reason` or `[DONE]` as a
truncated response. The built-in provider retries transport failures.
For accounting, send `prompt_tokens` and `completion_tokens` on the finish
frame or a subsequent frame with empty `choices`. Intermediate content
frames can carry placeholder zeros and are ignored.

For both streaming and non-streaming responses, the built-in provider
requires two non-negative integer counts with a positive total. Missing
or invalid counts on a completed response raise `ModelError` without
resending the request. Reconcile that potentially billable call with the
endpoint. An evaluator failure appears as `eval.failed` in the event log.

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
