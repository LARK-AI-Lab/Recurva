"""Recurva protocol values, kept as plain dataclasses.

Nothing here verifies anything at read time. Definitions are validated once
when a run starts; records are immutable once created.
"""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from .store import Snapshot

if TYPE_CHECKING:
    from .sdk import EvalContext, RunContext, StepContext

Metrics = dict[str, float]


# ---------------------------------------------------------------------------
# Candidates and commits (001)


@dataclass(frozen=True)
class Candidate:
    """A proposed set of target snapshots; frozen when committed.

    ``name`` labels the candidate's curves; keep it stable across steps (a role
    such as "inv1" or "lower", not a value) so its metrics form one curve.
    ``main`` marks the step's primary candidate, whose metrics also form the
    layer's "main" curve. A single-candidate commit is main by default; a
    commit has at most one main candidate.
    """

    targets: Mapping[str, Snapshot]
    name: str = ""
    parents: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)
    main: bool = False


@dataclass(frozen=True)
class CommittedCandidate:
    """A candidate with its official identity inside a LayerRun."""

    id: str  # "<run_id>/s<step>/c<index>"
    run_id: str
    step: int
    index: int
    targets: Mapping[str, Snapshot]
    name: str
    parents: tuple[str, ...]
    metadata: Mapping[str, Any]
    main: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "targets", MappingProxyType(dict(self.targets)))
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "run_id": self.run_id,
            "step": self.step,
            "index": self.index,
            "name": self.name,
            "parents": list(self.parents),
            "targets": {k: v.to_json() for k, v in self.targets.items()},
            "metadata": dict(self.metadata),
            "main": self.main,
        }


@dataclass(frozen=True)
class Commit:
    """What a Method step returns: one batch of candidates (possibly empty)."""

    candidates: Sequence[Candidate]
    stop: bool = False  # Method requests the run to stop after this step
    summary: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Abort:
    """A step that produced no commit."""

    reason: str
    stop: bool = False


StepResult = Commit | Abort


# ---------------------------------------------------------------------------
# Evaluation (002)


@dataclass(frozen=True)
class EvaluationRecord:
    """Complete trusted result of evaluating one candidate on one suite.

    A record has two parallel parts:

    * ``metrics`` -- the metric vector (Metrics X or Metrics Y). It may be empty:
      a suite can give feedback without any score.
    * the feedback payload -- ``cases``, ``diagnostics`` (traces, rendered
      outputs, reasons) and ``artifacts`` (snapshots).

    For X, the layer's ``feedback`` policy projects the whole record into the
    Feedback View a Method reads; for Y, the record stays sealed.
    Objectives reduce metrics to a scalar. X objectives are optional. Layers
    with Y suites must declare an objective for retention.
    """

    metrics: Metrics
    cases: Sequence[Mapping[str, Any]] = ()
    diagnostics: Mapping[str, Any] = field(default_factory=dict)
    artifacts: Mapping[str, Snapshot] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "cases", tuple(self.cases))

    def to_json(self) -> dict[str, Any]:
        return {
            "metrics": dict(self.metrics),
            "cases": [dict(c) for c in self.cases],
            "diagnostics": dict(self.diagnostics),
            "artifacts": {k: v.to_json() for k, v in self.artifacts.items()},
        }


@runtime_checkable
class Evaluator(Protocol):
    async def evaluate(
        self, candidate: CommittedCandidate, ctx: EvalContext
    ) -> EvaluationRecord: ...


@runtime_checkable
class Executor(Protocol):
    """Runs a committed candidate once; X and Y evaluators share the result.

    Use it when one execution yields both visible evidence (X) and sealed
    evidence (Y), e.g. an agent rollout that is also graded. The result must
    be JSON-serialisable (Snapshots allowed); it is stored sealed in the log
    so resume never re-executes a finished candidate. Methods cannot read it.
    """

    async def execute(self, candidate: CommittedCandidate, ctx: EvalContext) -> Any: ...


FeedbackPolicy = Callable[[CommittedCandidate, Mapping[str, EvaluationRecord]], Mapping[str, Any]]
Objective = Callable[[Mapping[str, EvaluationRecord]], float | None]


@dataclass(frozen=True)
class FeedbackView:
    """The X projection a Method may read for one committed candidate."""

    candidate_id: str
    step: int
    payload: Mapping[str, Any]
    failed: bool = False


def feedback_full(
    candidate: CommittedCandidate, x: Mapping[str, EvaluationRecord]
) -> dict[str, Any]:
    """Preset: metrics, per-case results and diagnostics of every X suite."""
    return {
        name: {
            "metrics": dict(r.metrics),
            "cases": [dict(c) for c in r.cases],
            "diagnostics": dict(r.diagnostics),
            "artifacts": {k: v.to_json() for k, v in r.artifacts.items()},
        }
        for name, r in x.items()
    }


def feedback_metrics(
    candidate: CommittedCandidate, x: Mapping[str, EvaluationRecord]
) -> dict[str, Any]:
    """Preset: per-suite metric vectors only."""
    return {name: {"metrics": dict(r.metrics)} for name, r in x.items()}


@dataclass(frozen=True)
class _PrimaryMetric:
    name: str
    suite: str | None

    def __call__(self, records: Mapping[str, EvaluationRecord]) -> float | None:
        if not records:
            return None
        if self.suite is None and len(records) > 1:
            raise ValueError("primary_metric requires suite= when multiple suites are present")
        rec = records.get(self.suite) if self.suite is not None else next(iter(records.values()))
        if rec is None:
            return None
        value = rec.metrics.get(self.name)
        return float(value) if value is not None and math.isfinite(value) else None


def primary_metric(name: str, suite: str | None = None) -> Objective:
    """Select a metric from a named suite, or from the only declared suite."""
    return _PrimaryMetric(name, suite)


# ---------------------------------------------------------------------------
# Retention (002)


@dataclass(frozen=True)
class Scored:
    candidate: CommittedCandidate
    objective: float | None


RetentionPolicy = Callable[[Sequence[Scored], float | None], Sequence[str]]


def retain_none(scored: Sequence[Scored], baseline: float | None) -> list[str]:
    """Retain nothing: for algorithms whose own selection must not be overridden by Y.

    Y is still computed and sealed (visible to the Developer), but no candidate
    becomes a retained output on its strength.
    """
    return []


def retain_best(scored: Sequence[Scored], baseline: float | None) -> list[str]:
    """Default: keep the single best Y objective if it beats the baseline."""
    valid = [s for s in scored if s.objective is not None and math.isfinite(s.objective)]
    if not valid:
        return []
    best = max(valid, key=lambda s: s.objective)  # type: ignore[arg-type,return-value]
    if baseline is not None and best.objective is not None and best.objective <= baseline:
        return []
    return [best.candidate.id]


# ---------------------------------------------------------------------------
# Budgets (003)

BudgetMode = Literal["hard", "soft", "observe"]


@dataclass(frozen=True)
class Limit:
    amount: float
    mode: BudgetMode = "hard"


@dataclass(frozen=True)
class Budget:
    """Per-run limits by dimension, e.g. {"input_tokens": Limit(2e6), "cost_usd": Limit(5)}.

    Known dimensions: input_tokens, output_tokens, cost_usd, wall_seconds,
    evaluations, child_runs, steps. Any other name is allowed and only
    enforced against usage reported under that name.
    """

    limits: Mapping[str, Limit] = field(default_factory=dict)

    def validate(self) -> None:
        for dim, limit in self.limits.items():
            if limit.mode not in ("hard", "soft", "observe"):
                raise ValueError(f"invalid budget mode for {dim!r}: {limit.mode!r}")
            if not math.isfinite(limit.amount) or limit.amount < 0:
                raise ValueError(f"budget for {dim!r} must be finite and non-negative")


# ---------------------------------------------------------------------------
# Nesting (003)


@dataclass(frozen=True)
class NestingPolicy:
    """Parent-child edge policy.

    observe: fields of the child's result returned to the caller. Allowed
        values: "status", "retained", "x", "y", "steps", "cost", "outputs".
        "y" exposes the child's sealed Y to the *caller* only; it is never
        visible to the child itself.
    mutate: which child parts a request may override: "targets", "params".
    """

    observe: frozenset[str] = frozenset({"status", "retained", "cost"})
    mutate: frozenset[str] = frozenset({"targets", "params"})
    budget: Budget | None = None  # extra limits for each child run on this edge


@dataclass(frozen=True)
class InnerLayer:
    definition: LayerDefinition
    policy: NestingPolicy = field(default_factory=NestingPolicy)


# ---------------------------------------------------------------------------
# Methods and layers (001)


@runtime_checkable
class Method(Protocol):
    async def step(self, ctx: StepContext) -> StepResult: ...


class MethodBase:
    """Convenience base: optional hooks and checkpointable state."""

    async def initialize(self, ctx: RunContext) -> None:  # noqa: B027 - optional hook
        pass

    async def step(self, ctx: StepContext) -> StepResult:  # pragma: no cover - abstract
        raise NotImplementedError

    async def finalize(self, ctx: RunContext) -> None:  # noqa: B027 - optional hook
        pass

    def state(self) -> Any:
        """JSON-serialisable algorithm state for checkpoints (default: none)."""
        return None

    def load_state(self, state: Any) -> None:  # noqa: B027 - optional hook
        pass


@dataclass(frozen=True)
class Controls:
    max_steps: int = 1
    await_x: bool = True  # wait for X feedback of a commit before the next step
    eval_concurrency: int = 4  # concurrent candidate evaluations per run
    stop_when: Callable[[Sequence[FeedbackView]], bool] | None = None


@dataclass(frozen=True)
class LayerDefinition:
    """Static description of one loop layer."""

    name: str
    targets: Mapping[str, Snapshot | Any]  # Snapshot, JSON value, or TreeValue
    method: Callable[[], Method] | None = None
    x: Mapping[str, Evaluator] = field(default_factory=dict)
    y: Mapping[str, Evaluator] = field(default_factory=dict)
    execute: Executor | None = None  # optional shared execution for X and Y
    feedback: FeedbackPolicy = feedback_full
    objective_x: Objective | None = None
    objective_y: Objective | None = None
    retention: RetentionPolicy = retain_best
    controls: Controls = field(default_factory=Controls)
    budget: Budget = field(default_factory=Budget)
    params: Mapping[str, Any] = field(default_factory=dict)
    inner: Mapping[str, InnerLayer] = field(default_factory=dict)
    mutation_boundary: Mapping[str, Callable[[Snapshot, Snapshot], str | None]] = field(
        default_factory=dict
    )
    goal: str = ""

    def level(self) -> int:
        """Nesting level: 0 for a layer without inner layers, else 1 + deepest inner."""
        if not self.inner:
            return 0
        return 1 + max(inner.definition.level() for inner in self.inner.values())

    def validate(self) -> None:
        self._validate(frozenset())

    def _validate(self, ancestors: frozenset[int]) -> None:
        if id(self) in ancestors:
            raise ValueError(f"cycle in inner layers at {self.name!r}")
        if not self.name:
            raise ValueError("LayerDefinition needs a name")
        if self.name in (".", "..") or any(ch in self.name for ch in "/\\:\0"):
            raise ValueError(f"invalid layer name: {self.name!r}")
        self.budget.validate()
        if self.controls.eval_concurrency < 1:
            raise ValueError("eval_concurrency must be >= 1")
        if self.method is None:
            # Methodless boundary layers are not supported yet.
            raise ValueError(f"layer {self.name!r}: a Method factory is required")
        if self.y and self.objective_y is None:
            raise ValueError(
                f"layer {self.name!r}: Y suites need objective_y (e.g. primary_metric)"
            )
        for role, suites, objective in (
            ("x", self.x, self.objective_x),
            ("y", self.y, self.objective_y),
        ):
            if isinstance(objective, _PrimaryMetric):
                if objective.suite is None and len(suites) > 1:
                    raise ValueError(
                        f"objective_{role}: primary_metric requires suite= for multiple suites"
                    )
                if objective.suite is not None and objective.suite not in suites:
                    raise ValueError(f"objective_{role}: unknown suite {objective.suite!r}")
        if self.controls.max_steps < 1:
            raise ValueError(f"layer {self.name!r}: max_steps must be >= 1")
        for name, inner in self.inner.items():
            if not isinstance(inner, InnerLayer):
                raise ValueError(f"layer {self.name!r}: inner {name!r} must be an InnerLayer")
            policy = inner.policy
            unknown = policy.observe - {"status", "retained", "x", "y", "steps", "cost", "outputs"}
            if unknown:
                raise ValueError(f"unknown observe fields: {sorted(unknown)}")
            if invalid := policy.mutate - {"targets", "params"}:
                raise ValueError(f"unknown mutate fields: {sorted(invalid)}")
            if policy.budget is not None:
                policy.budget.validate()
            inner.definition._validate(ancestors | {id(self)})


# ---------------------------------------------------------------------------
# Results


RunStatus = Literal["completed", "stopped", "failed", "cancelled", "budget_exhausted"]


@dataclass(frozen=True)
class RunResult:
    """Complete (developer-visible) result of a LayerRun."""

    run_id: str
    layer: str
    status: RunStatus
    steps: int
    candidates: Sequence[CommittedCandidate]
    x: Mapping[str, Mapping[str, EvaluationRecord]]  # candidate id -> suite -> record
    y: Mapping[str, Mapping[str, EvaluationRecord]]
    objective_x: Mapping[str, float | None]
    objective_y: Mapping[str, float | None]
    retained: Sequence[str]
    retained_targets: Mapping[str, Snapshot]
    cost: Mapping[str, float]
    outputs: Mapping[str, Any]
    error: str | None = None


@dataclass(frozen=True)
class ChildView:
    """The projection of a child RunResult the caller is allowed to see."""

    run_id: str
    layer: str
    fields: Mapping[str, Any]

    def __getitem__(self, key: str) -> Any:
        if key not in self.fields:
            raise KeyError(f"field {key!r} is not granted by the nesting policy")
        return self.fields[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.fields.get(key, default)


ChildRequestFn = Callable[..., Awaitable[ChildView]]
