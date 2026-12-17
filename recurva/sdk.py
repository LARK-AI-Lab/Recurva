"""Scoped contexts handed to Methods and Evaluators.

Visibility is enforced by the *shape* of these facades, not by per-read
proofs:

* A Method (StepContext) can read its base targets, its own committed
  candidates, and released X Feedback Views. No method here returns its own
  layer's Y, retention decisions, or unreleased X records.
* An Evaluator (EvalContext) is trusted: it sees the candidate, can invoke
  declared inner layers (``trusted-evaluation``), and reports usage. Whether
  it is running X or Y is known to the runtime, never to the Method.
* A caller of a child run receives only the ChildView fields granted by the
  edge's NestingPolicy.

This is advisory enforcement inside one process.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, TypeVar

from .models import ChatResponse, ModelError, OpenAIProvider
from .store import Snapshot
from .types import ChildView, CommittedCandidate, FeedbackView

if TYPE_CHECKING:
    from .runtime import _Run

T = TypeVar("T")

_RESERVED = {"seq", "t", "type", "type_", "run", "layer", "depth", "sealed", "user_fields"}


def _observation_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """Preserve application fields without letting them change journal metadata."""
    conflicts = fields.keys() & _RESERVED
    if conflicts:
        fields["user_fields"] = {key: fields.pop(key) for key in conflicts}
    return fields


class _Common:
    """Shared by every context: storage, models, logging, usage."""

    def __init__(self, run: _Run) -> None:
        self._run = run

    @property
    def run_id(self) -> str:
        return self._run.id

    @property
    def layer(self) -> str:
        return self._run.defn.name

    @property
    def params(self) -> Mapping[str, Any]:
        return self._run.params

    # -- storage (content addressed, immutable) --------------------------------

    def put_json(self, value: Any) -> Snapshot:
        return self._run.store.put_json(value)

    def put_tree(self, files: Mapping[str, bytes | str]) -> Snapshot:
        return self._run.store.put_tree(files)

    def read_json(self, snap: Snapshot) -> Any:
        return self._run.store.read_json(snap)

    def read_tree(self, snap: Snapshot) -> dict[str, bytes]:
        return self._run.store.read_tree(snap)

    def read_tree_text(self, snap: Snapshot) -> dict[str, str]:
        return self._run.store.read_tree_text(snap)

    def materialize(self, snap: Snapshot, dest: str) -> str:
        return str(self._run.store.materialize(snap, dest))

    # -- models ----------------------------------------------------------------

    async def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        model: str = "default",
        sealed: bool | None = None,
        **kwargs: Any,
    ) -> ChatResponse:
        """Call a declared model resource; usage is charged to this run per call."""
        sealed = self._seal(sealed)
        provider = self._run.sched.models.get(model)
        if provider is None:
            raise KeyError(f"model resource {model!r} is not declared")
        if (
            isinstance(provider, OpenAIProvider)
            and not provider.price
            and self._run.account.has_hard_limit("cost_usd")
        ):
            raise ModelError(f"model {model!r} requires price for a hard cost_usd budget")
        resp = await provider.chat(messages, **kwargs)
        self._run.charge(
            resp.usage,
            source=f"model:{model}",
            sealed=sealed,
            latency_s=round(resp.latency_s, 3),
            model=resp.model,
            attempts=resp.attempts,
            retry_wait_s=resp.retry_wait_s,
            failed_s=resp.failed_s,
            errors=list(resp.errors),
            **self._where(),
        )
        return resp

    def sync_model(self, model: str = "default", *, sealed: bool | None = None) -> SyncModel:
        """A blocking client for code running in a worker thread (agent loops).

        Every call runs on the event loop, so usage is charged (and hard
        budgets enforced) per call, exactly like ``await ctx.chat(...)``.
        """
        self._seal(sealed)
        return SyncModel(self, model, sealed)

    # -- observation -------------------------------------------------------------

    def usage(
        self, amounts: Mapping[str, float], *, source: str = "", sealed: bool | None = None
    ) -> None:
        """Report resource usage (tokens, cost, ...) incurred on this run's behalf.

        Safe to call from worker threads.
        """
        self._run.charge(amounts, source=source, sealed=self._seal(sealed), **self._where())

    def log(self, message: str = "", **fields: Any) -> None:
        self._run.emit("log", message=message, sealed=self._sealed, **_observation_fields(fields))

    def metric(self, name: str, value: float, **fields: Any) -> None:
        """A custom curve point (run, layer, step, name, value).

        ``step`` defaults to the current Step (in an Evaluator: the evaluated
        candidate's Step). Use "/" in ``name`` to group curves, e.g.
        ``ctx.metric("harness/always_on_chars", n)``.
        """
        point = {**self._where(), **_observation_fields(fields)}
        self._run.emit("metric", name=name, value=float(value), sealed=self._sealed, **point)

    def heartbeat(self, **progress: Any) -> None:
        """Liveness/progress signal for long work; replaces wall-clock timeouts."""
        self._run.emit("heartbeat", sealed=self._sealed, **_observation_fields(progress))

    @property
    def _sealed(self) -> bool:
        return False

    _trusted = False  # only evaluator/executor contexts may seal usage explicitly

    def _where(self) -> dict[str, Any]:
        """Where in the run this context acts (attributes usage and metrics to a Step)."""
        return {"step": self._run.steps}

    def _seal(self, sealed: bool | None) -> bool:
        if sealed is None:
            return self._sealed
        if self._sealed and not sealed:
            raise PermissionError("a sealed (Y) context cannot report visible usage")
        if sealed and not self._trusted:
            raise PermissionError("only trusted evaluation contexts may seal usage")
        return sealed


class SyncModel:
    """Blocking facade over ``ctx.chat`` for worker threads."""

    def __init__(self, ctx: _Common, model: str, sealed: bool | None) -> None:
        self._ctx, self.model, self._sealed = ctx, model, sealed

    def chat(self, messages: Sequence[Mapping[str, Any]], **kwargs: Any) -> ChatResponse:
        loop = self._ctx._run.sched._loop
        if loop is None or not loop.is_running():
            raise RuntimeError("the experiment is not running")
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            raise RuntimeError("SyncModel blocks: use `await ctx.chat(...)` on the event loop")
        coro = self._call(messages, kwargs)
        return asyncio.run_coroutine_threadsafe(coro, loop).result()

    async def _call(
        self, messages: Sequence[Mapping[str, Any]], kwargs: dict[str, Any]
    ) -> ChatResponse:
        # run_coroutine_threadsafe creates a task outside the caller's cancellation tree.
        run = self._ctx._run
        if run.closing:
            raise asyncio.CancelledError
        task = asyncio.current_task()
        assert task is not None
        run.sync_calls.add(task)
        try:
            return await self._ctx.chat(messages, model=self.model, sealed=self._sealed, **kwargs)
        finally:
            run.sync_calls.discard(task)


class Targets:
    def __init__(self, run: _Run) -> None:
        self._run = run

    def names(self) -> list[str]:
        return sorted(self._run.base)

    def base(self, name: str) -> Snapshot:
        return self._run.base[name]

    def all_base(self) -> dict[str, Snapshot]:
        return dict(self._run.base)


class RunContext(_Common):
    """Given to Method.initialize / finalize."""

    def __init__(self, run: _Run) -> None:
        super().__init__(run)
        self.targets = Targets(run)

    @property
    def outputs(self) -> dict[str, Any]:
        """Free-form run outputs (returned to a caller only if 'outputs' is observed)."""
        return self._run.outputs

    def candidates(self) -> list[CommittedCandidate]:
        return list(self._run.candidates)

    def views(self) -> list[FeedbackView]:
        """Every X Feedback View released so far, oldest first."""
        return list(self._run.views)


class Feedback:
    def __init__(self, run: _Run) -> None:
        self._run = run

    def views(self) -> list[FeedbackView]:
        return list(self._run.views)

    def for_candidate(self, candidate_id: str) -> FeedbackView | None:
        return next((v for v in self._run.views if v.candidate_id == candidate_id), None)

    async def wait(self, candidate_ids: Sequence[str]) -> list[FeedbackView]:
        """Wait until X feedback for these candidates is released."""
        tasks = [self._run.x_tasks[c] for c in candidate_ids if c in self._run.x_tasks]
        if tasks:
            await asyncio.gather(*(asyncio.shield(task) for task in tasks), return_exceptions=True)
        return [v for c in candidate_ids if (v := self.for_candidate(c)) is not None]


class Children:
    """Invoke declared inner layers."""

    def __init__(self, run: _Run, kind: str, origin: Mapping[str, Any]) -> None:
        self._run = run
        self._kind = kind
        self._origin = dict(origin)

    def names(self) -> list[str]:
        return sorted(self._run.defn.inner)

    async def run(
        self,
        name: str,
        *,
        targets: Mapping[str, Snapshot] | None = None,
        params: Mapping[str, Any] | None = None,
        label: str = "",
    ) -> ChildView:
        # The call index makes the child's identity deterministic (for resume)
        # even when one step or evaluation invokes the same layer repeatedly.
        origin = {**self._origin, "layer": name, "label": label}
        origin["call"] = self._run.next_call(origin)
        return await self._run.sched.run_child(
            self._run,
            name,
            kind=self._kind,
            origin=origin,
            targets=targets,
            params=params,
            label=label,
        )

    async def gather(self, *calls: Awaitable[T]) -> list[T]:
        """Preserve input order and finish sibling cleanup before propagating failure."""
        tasks = [asyncio.ensure_future(call) for call in calls]
        try:
            return list(await asyncio.gather(*tasks))
        except BaseException:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise


class Checkpoint:
    def __init__(self, run: _Run, step: int) -> None:
        self._run, self._step = run, step

    def save(self, state: Any = None) -> Snapshot:
        """Persist Method state (default: ``method.state()``) for resume."""
        if state is None and self._run.method is not None and hasattr(self._run.method, "state"):
            state = self._run.method.state()
        snap = self._run.store.put_json(state)
        self._run.emit("checkpoint", step=self._step, state=snap)
        return snap


class StepContext(RunContext):
    """Given to Method.step."""

    def __init__(self, run: _Run, step: int) -> None:
        super().__init__(run)
        self.step = step
        self.feedback = Feedback(run)
        self.children = Children(run, "method-step", {"step": step})
        self.checkpoint = Checkpoint(run, step)

    def _where(self) -> dict[str, Any]:
        return {"step": self.step}

    def remaining_budget(self) -> dict[str, float]:
        return self._run.account.remaining()


class EvalContext(_Common):
    """Given to trusted Evaluators for one (candidate, suite) evaluation."""

    def __init__(self, run: _Run, candidate: CommittedCandidate, role: str, suite: str) -> None:
        super().__init__(run)
        self.candidate = candidate
        self.role = role  # evaluation channel, "x" or "y"
        self.suite = suite
        self.children = Children(
            run, "trusted-evaluation", {"candidate": candidate.id, "suite": suite, "role": role}
        )

    def _where(self) -> dict[str, Any]:
        return {"step": self.candidate.step, "candidate": self.candidate.id, "role": self.role}

    async def execution(self) -> Any:
        """The candidate's shared execution result (LayerDefinition.execute)."""
        return await self._run.execution(self.candidate)

    _trusted = True

    @property
    def _sealed(self) -> bool:
        return self.role == "y"
