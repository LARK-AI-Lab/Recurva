# API reference

Everything exported from `recurva`. Signatures here are taken from the
installed package, not transcribed.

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

`validate()` raises `ValueError` for exactly four things: an empty `name`, a
missing `method`, a `y` suite without `objective_y`, and `max_steps < 1`.
Everything else that can go wrong is a silent default — see
[Defining a layer](defining-a-layer.md).

## Controls

| Field | Type | Default | Meaning |
|---|---|---|---|
| `max_steps` | `int` | `1` | upper bound on steps |
| `await_x` | `bool` | `True` | each step waits for the previous candidates' X |
| `eval_concurrency` | `int` | `4` | concurrent evaluations within this layer |
| `stop_when` | `Callable[[Sequence[FeedbackView]], bool] \| None` | `None` | stop early; reads X views only |

## Budget and Limit

```python
Budget({"cost_usd": Limit(50.0, "hard"), "model_calls": Limit(20_000, "observe")})
```

| | |
|---|---|
| `Limit.amount` | `float` |
| `Limit.mode` | `"hard"` (cancel that subtree), `"soft"` (warn), `"observe"` (record only); default `"hard"` |

Dimensions: `input_tokens`, `output_tokens`, `model_calls`, `cost_usd`,
`wall_seconds`, `evaluations`, `child_runs`, `steps`. See
[Budgets and limits](budgets.md).

## NestingPolicy and InnerLayer

| `NestingPolicy` | Type | Default |
|---|---|---|
| `observe` | `frozenset[str]` | `{"status", "retained", "cost"}` |
| `mutate` | `frozenset[str]` | `{"targets", "params"}` |
| `budget` | `Budget \| None` | `None` — extra limits per child on this edge |

`observe` accepts `status`, `retained`, `x`, `y`, `steps`, `cost`, `outputs`.
**`"y"` is not included by default.** `mutate` accepts `targets`, `params`.

`InnerLayer(definition: LayerDefinition, policy: NestingPolicy = NestingPolicy())`.

## What a Method returns

```python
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

**`EvalContext`** (given to an Evaluator) adds `candidate`, `role` (`"x"` or
`"y"`, never shown to a Method), `suite`, `children`, and `await execution()`
for the shared Executor result.

## Policy helpers

```python
feedback_full(candidate, x)      # metrics, cases and diagnostics of every X suite
feedback_metrics(candidate, x)   # per-suite metric vectors only
primary_metric(name, suite=None) # -> Objective
retain_best(scored, baseline)    # keep the single best Y if it beats the baseline
retain_none(scored, baseline)    # retain nothing; Y is still computed and sealed
```

`Scored` is `(candidate: CommittedCandidate, objective: float | None)`.
A `FeedbackView` is `(candidate_id, step, payload, failed=False)`.

## Running

```python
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

`status` is one of `completed`, `stopped`, `cancelled`, `failed`.

A child run comes back as a **`ChildView`** — `run_id`, `layer`, and `fields`,
which holds only what the edge's `observe` granted.

## Providers

```python
OpenAIProvider.from_env(model: str, *, prefix: str = "", **kwargs)
FakeProvider(respond: Callable[[messages, kwargs], str | Mapping], name="fake")
load_dotenv()
```

`read_sse_stream(resp, *, idle_timeout_s=None)` and `set_read_timeout(resp,
seconds)` are public so a custom provider can reuse the streaming logic. See
[Models and providers](models.md).
