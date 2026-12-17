# API reference

This hand-written reference covers the public exports of `recurva`.
`tests/test_docs.py` checks names, status values and selected constructor
fields against the package.

```python
from recurva import LayerDefinition, Experiment, Candidate, Commit  # etc.
```

## LayerDefinition

The declaration of one layer. `validate()` is called for you when the run
starts.

| Field | Type | Default | Meaning |
|---|---|---|---|
| `name` | `str` | — | required, non-empty |
| `targets` | `Mapping[str, Snapshot \| Any]` | — | what this layer optimizes; plain values are stored for you |
| `method` | `Callable[[], Method] \| None` | `None` | zero-argument factory; **required** |
| `x` | `Mapping[str, Evaluator]` | `{}` | suites the Method may see, through `feedback` |
| `y` | `Mapping[str, Evaluator]` | `{}` | suites sealed from the Method |
| `execute` | `Executor \| None` | `None` | one execution per candidate, shared by X and Y |
| `feedback` | `FeedbackPolicy` | `feedback_full` | how an X record becomes a view |
| `objective_x` | `Objective \| None` | `None` | optional: reduce X metrics to a number |
| `objective_y` | `Objective \| None` | `None` | **required when `y` is set** |
| `retention` | `RetentionPolicy` | `retain_best` | what survives the run |
| `controls` | `Controls` | `Controls()` | stopping and concurrency |
| `budget` | `Budget` | `Budget()` | limits for this layer |
| `params` | `Mapping[str, Any]` | `{}` | run-scoped knobs; a parent may override them |
| `inner` | `Mapping[str, InnerLayer]` | `{}` | declared child layers |
| `mutation_boundary` | `Mapping[str, Callable[[Snapshot, Snapshot], str \| None]]` | `{}` | per-target legality check; return a reason to reject |
| `goal` | `str` | `""` | free-text note, recorded in the log |

`validate()` checks the layer name, Method factory, required Y objective,
positive step and concurrency limits, and budgets. It validates nested
`InnerLayer` definitions recursively, rejecting cycles and unknown policy
permissions. See [Defining a layer](defining-a-layer.md).

## Snapshots and storage

`Snapshot(kind, digest)` refers to immutable JSON or file-tree content in
`Store(root)`. Use `TreeValue(files)` for initial tree targets with relative
POSIX paths and text or byte contents. Plain mappings become JSON.
`Experiment.store` exposes the same snapshot operations as the contexts
below, plus `events()` for reading the event log.

## Controls

| Field | Type | Default | Meaning |
|---|---|---|---|
| `max_steps` | `int` | `1` | upper bound on steps |
| `await_x` | `bool` | `True` | each step waits for the previous candidates' X |
| `eval_concurrency` | `int` | `4` | concurrent (candidate, role) groups per run |
| `stop_when` | `Callable[[Sequence[FeedbackView]], bool] \| None` | `None` | stop early; reads X views only |

## Budget and Limit

```python
Budget({"cost_usd": Limit(50.0, "hard"), "model_calls": Limit(20_000, "hard")})
```

| | |
|---|---|
| `Limit.amount` | finite, non-negative `float` |
| `Limit.mode` | `"hard"` (cancel that subtree), `"soft"` (warn), `"observe"` (record only); default `"hard"` |

Dimensions: `input_tokens`, `output_tokens`, `model_calls`, `cost_usd`,
`wall_seconds`, `evaluations`, `child_runs`, `steps`. See
[Budgets and limits](budgets.md).

A hard limit raises `BudgetExceeded` on a charge above the limit.
The affected run ends with status `budget_exhausted`.

## NestingPolicy and InnerLayer

| `NestingPolicy` | Type | Default |
|---|---|---|
| `observe` | `frozenset[str]` | `{"status", "retained", "cost"}` |
| `mutate` | `frozenset[str]` | `{"targets", "params"}` |
| `budget` | `Budget \| None` | `None` — extra limits per child on this edge |

`observe` accepts `status`, `retained`, `x`, `y`, `steps`, `cost`, `outputs`.
**`"y"` is not included by default.** `mutate` accepts `targets`, `params`.

`InnerLayer(definition: LayerDefinition, policy: NestingPolicy = NestingPolicy())`.

A `ChildView` always has `run_id`, `layer` and a `fields` mapping. Use
`child[key]` for a required field or `child.get(key, default)` for an optional one.

| `observe` permission | Keys in `fields` |
|---|---|
| `status` | `status`, `error` |
| `retained` | `retained`, `retained_targets` |
| `x` | `x` (metrics only by candidate and suite), `objective_x` (by candidate ID) |
| `y` | `y` (metrics only by candidate and suite), `objective_y` (by candidate ID) |
| `steps` | `steps` |
| `cost` | `cost` (including descendants) |
| `outputs` | `outputs` |

## What a Method returns

```text
Commit(candidates: Sequence[Candidate], stop: bool = False, summary: Mapping = {})
Abort(reason: str, stop: bool = False)        # a step that produced nothing
```

| `Candidate` | Type | Default | Meaning |
|---|---|---|---|
| `targets` | `Mapping[str, Snapshot]` | — | the proposed artifact |
| `name` | `str` | `""` | curve identity — use a stable role name |
| `parents` | `tuple[str, ...]` | `()` | lineage |
| `metadata` | `Mapping[str, Any]` | `{}` | free-form; put values here, not in `name` |
| `main` | `bool` | `False` | at most one per commit; gets a `main` curve |

Once committed it becomes a `CommittedCandidate`, adding `id`, `run_id`,
`step` and `index`. The `id` has the form `<run>/s<step>/c<index>`.

## What an Evaluator returns

| `EvaluationRecord` | Type | Default |
|---|---|---|
| `metrics` | `Metrics` | — the metric vector; may be empty |
| `cases` | `Sequence[Mapping[str, Any]]` | `()` |
| `diagnostics` | `Mapping[str, Any]` | `{}` |
| `artifacts` | `Mapping[str, Snapshot]` | `{}` |

## Protocols

```python
class Method(Protocol):
    async def step(self, ctx: StepContext) -> Commit | Abort: ...

class Evaluator(Protocol):
    async def evaluate(self, candidate: CommittedCandidate, ctx: EvalContext) -> EvaluationRecord: ...

class Executor(Protocol):
    async def execute(self, candidate: CommittedCandidate, ctx: EvalContext) -> Any: ...
```

`MethodBase` additionally provides `initialize(ctx)`, `finalize(ctx)`, `state()`
and `load_state(state)`; only `step` is required of you.

## Contexts

Shared by all three (`RunContext`, `StepContext`, `EvalContext`):

| | |
|---|---|
| `run_id`, `layer`, `params` | properties |
| `put_json(v)`, `read_json(s)` | JSON snapshots |
| `put_tree(files)`, `read_tree(s)`, `read_tree_text(s)` | file-tree snapshots |
| `materialize(snap, dest)` | write a snapshot to disk |
| `await chat(messages, *, model="default", sealed=None, **kw)` | a model call on the loop |
| `sync_model(model="default", *, sealed=None)` | a `SyncModel` for worker threads |
| `usage(amounts, *, source="", sealed=None)` | report your own costs |
| `log(message, **fields)`, `metric(name, value, **fields)`, `heartbeat(**progress)` | |

**`RunContext`** (given to `initialize` / `finalize`) adds `targets`
(`.names()`, `.base(name)`, `.all_base()`), `outputs`, `candidates()` and
`views()`.

**`StepContext`** (given to `step`) adds `step`, `feedback` (`.views()`,
`.for_candidate(id)`, `await .wait(ids)`), `children` (`.names()`,
`await .run(name, *, targets=None, params=None, label="")`, `await .gather(*calls)`),
`checkpoint.save(state=None)` and `remaining_budget()`.

**`EvalContext`** adds `candidate`, `role`, `suite` and `children`. Evaluators
have role `"x"` or `"y"` and may call `await ctx.execution()`. The shared
Executor has role `"exec"` and suite `"execute"`. It returns JSON-compatible
data, which may include nested `Snapshot` references.

## Policy helpers

```python
feedback_full(candidate, x)      # metrics, cases, diagnostics and artifacts of every X suite
feedback_metrics(candidate, x)   # per-suite metric vectors only
primary_metric(name, suite=None) # -> Objective
retain_best(scored, baseline)    # highest comparable Y, runtime passes baseline=None
retain_none(scored, baseline)    # retain nothing; Y is still computed and sealed
```

`primary_metric` returns `None` for a missing suite or metric. Specify
`suite` for multiple suites to avoid depending on record order.
A non-null baseline supplied directly to `retain_best` requires a strict gain.

`Scored` is `(candidate: CommittedCandidate, objective: float | None)`.
A `FeedbackView` is `(candidate_id, step, payload, failed=False)`.

## Running

```text
Experiment(root: str | Path, *, models: Mapping[str, ModelProvider] | None = None)
await Experiment(...).run(definition, *, params=None, resume=False) -> RunResult

run(definition, root, *, models=None, params=None, resume=False) -> RunResult  # sync wrapper
```

`Experiment` also has `interrupt()` and `on_shutdown(hook)`.

## RunResult

| Field | Type |
|---|---|
| `run_id`, `layer`, `status`, `steps` | `str`, `str`, `RunStatus`, `int` |
| `candidates` | `Sequence[CommittedCandidate]` |
| `x`, `y` | `Mapping[candidate_id, Mapping[suite, EvaluationRecord]]` |
| `objective_x`, `objective_y` | `Mapping[candidate_id, float \| None]` |
| `retained` | `Sequence[str]` — candidate ids |
| `retained_targets` | `Mapping[str, Snapshot]` |
| `cost` | `Mapping[str, float]` |
| `outputs` | `Mapping[str, Any]` |
| `error` | `str \| None` |

`RunStatus` is one of `completed`, `stopped`, `cancelled`, `failed`, `budget_exhausted`.

## Providers

```text
OpenAIProvider.from_env(model: str, *, prefix: str = "", **kwargs)
FakeProvider(respond: Callable[[messages, kwargs], str | Mapping], name="fake")
load_dotenv(path=".env")
```

A `ModelProvider` has a `name` and `async chat(messages, **kwargs)`.
It returns a `ChatResponse` with `message`, `usage`, `finish_reason`, `model`,
`latency_s`, `attempts`, `retry_wait_s`, `failed_s` and `errors`. Use
`SyncModel.chat` from worker threads. `load_dotenv` sets only unset variables.

## OpenAIProvider

`from_env` supplies the endpoint and key. Pass other options as keywords.

| Parameter | Default | Meaning |
|---|---|---|
| `model` | required | endpoint model ID |
| `base_url` | required | API base URL |
| `api_key` | required | credential |
| `name` | `"openai"` | provider name |
| `stream` | `True` | request a streaming response |
| `first_byte_timeout_s` | `600.0` | wait for streaming to start |
| `idle_timeout_s` | `180.0` | allowed silence during streaming |
| `request_timeout_s` | `900.0` | timeout for a non-streaming request |
| `max_attempts` | `6` | attempts including the first |
| `max_backoff_s` | `60.0` | backoff cap before jitter |
| `price` | `{}` | USD per million tokens. Set both `input_tokens` and `output_tokens` for a hard dollar budget |
| `defaults` | `{}` | request options |
| `max_concurrency` | `32` | simultaneous requests per provider |

The `recurva.models` helpers `read_sse_stream(resp, *, idle_timeout_s=None)` and `set_read_timeout(resp,
seconds)` are public so a custom provider can reuse the streaming logic. See
[Models and providers](models.md).
