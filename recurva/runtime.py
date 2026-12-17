"""Recurva scheduler: LayerRun lifecycle, Step loop, paired X/Y evaluation, nesting.

One asyncio Task per LayerRun. Execution goes outside-in (a parent starts a
child for the candidate it is evaluating or exploring) and results flow
inside-out (the child's projected ChildView returns to its caller).

    run.started
      step.started -> Method.step -> commit -> step.committed (+ auto checkpoint)
                                     -> (X eval -> feedback.released)
                                     -> (Y eval, sealed)
      ... until max_steps / Method stop / stop_when / budget
      wait for all evaluations
      objectives -> retention -> run.finished

No framework deadlines: only declared budgets stop work. Cancelling a run
cancels its evaluations and child runs; committed records are kept.

Interrupt and resume: SIGINT/SIGTERM (or ``Experiment.interrupt()``) runs the
registered shutdown hooks, cancels the run tree and records every run as
``run.finished(cancelled, interrupted)``. ``Experiment(root).run(defn,
resume=True)`` rebuilds state from the event log (journal.py) and continues
each run after its last committed Step. A child invocation is identified by
a deterministic key; a finished child is reused, an interrupted one resumed.
"""

from __future__ import annotations

import asyncio
import itertools
import math
import os
import signal
import threading
import time
import traceback
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from . import journal
from .budget import Account, BudgetExceeded, merge_limits
from .models import ModelProvider
from .sdk import EvalContext, RunContext, StepContext
from .store import Snapshot, Store, event_json
from .types import (
    Abort,
    ChildView,
    Commit,
    CommittedCandidate,
    EvaluationRecord,
    FeedbackView,
    LayerDefinition,
    Method,
    RunResult,
    RunStatus,
    Scored,
)

# Signal handlers belong to the process. Overlapping experiments on the main
# thread share one handler until the last run has released it.
_active: set[Experiment] = set()
_previous: dict[signal.Signals, Any] = {}


def _interrupt_all(signum: int, frame: Any) -> None:
    for exp in tuple(_active):
        if exp._loop is not None:
            exp._loop.call_soon_threadsafe(exp.interrupt)


class Experiment:
    """One experiment directory: store, event log, model resources, run tree."""

    def __init__(
        self,
        root: str | Path,
        *,
        models: Mapping[str, ModelProvider] | None = None,
    ) -> None:
        self.store = Store(root)
        self.models: dict[str, ModelProvider] = dict(models or {})
        self.journal = journal.load(self.store.events())
        self.runs: dict[str, _Run] = {}
        self.ledger_s = 0.0  # time spent in budget accounting (framework overhead)
        self.interrupted = False
        self._shutdown_hooks: list[Callable[[], None]] = []
        self._root: _Run | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    # -- lifecycle ---------------------------------------------------------------

    def on_shutdown(self, hook: Callable[[], None]) -> None:
        """Register a hook run on interrupt, before runs are cancelled.

        Use it to stop external work that a cancelled coroutine cannot stop
        by itself (containers, subprocesses, worker threads).
        """
        self._shutdown_hooks.append(hook)

    def interrupt(self) -> None:
        """Stop the whole experiment cleanly; it can be resumed later.

        Safe to call from any thread (e.g. from work running in a worker thread).
        """
        loop = self._loop
        if loop is not None and loop.is_running():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is not loop:
                loop.call_soon_threadsafe(self.interrupt)
                return
        if self.interrupted:
            return
        self.interrupted = True
        self.store.emit("experiment.interrupted")
        for hook in self._shutdown_hooks:
            try:
                hook()
            except Exception as exc:  # noqa: BLE001 - shutdown must continue
                self.store.emit("shutdown.hook_failed", error=f"{type(exc).__name__}: {exc}")
        if self._root is not None and self._root.task is not None:
            self._root.task.cancel()

    async def run(
        self,
        definition: LayerDefinition,
        *,
        params: Mapping[str, Any] | None = None,
        resume: bool = False,
    ) -> RunResult:
        """Run (or resume) the outermost LayerRun and wait for it."""
        definition.validate()
        if self._loop is not None:
            raise RuntimeError("this experiment is already running")
        self.journal = journal.load(self.store.replay())
        self._ids = itertools.count(self.journal.max_id + 1)
        prior = None
        if self.journal.runs:
            if not resume:
                raise ValueError(
                    f"{self.store.root} already holds runs; pass resume=True to continue them"
                )
            prior = self.journal.root(definition.name)
            if prior is None:
                raise ValueError(f"no root run of layer {definition.name!r} to resume")
            if prior.done:
                self.store.emit("experiment.resumed", run=prior.id, already_finished=True)
                return prior.result()
        self.interrupted = False
        self.runs.clear()
        self.ledger_s = 0.0
        self.store.emit(
            "experiment.resumed" if prior else "experiment.started",
            layer=definition.name,
            run=prior.id if prior else None,
            models={k: getattr(v, "name", type(v).__name__) for k, v in self.models.items()},
        )
        run = self._new_run(
            definition,
            parent=None,
            kind="root",
            origin={},
            params=params,
            targets=None,
            label="",
            edge_budget=None,
            key=journal.run_key(None, "root", {}, "", definition.name),
            prior=prior,
        )
        self._root = run
        self._loop = asyncio.get_running_loop()
        self._install_signal_handlers()
        started, store_before = time.monotonic(), self.store.busy_s
        try:
            result = await run.start()
        finally:
            self._loop = None
            self._remove_signal_handlers()
        wall = time.monotonic() - started
        store_s = self.store.busy_s - store_before
        self.store.emit(
            "experiment.finished",
            run=run.id,
            status=result.status,
            interrupted=self.interrupted,
            overhead={
                "wall_s": round(wall, 3),
                "store_s": round(store_s, 3),
                "ledger_s": round(self.ledger_s, 3),
                "fraction": round((store_s + self.ledger_s) / wall, 6) if wall > 0 else 0.0,
            },
        )
        return result

    def _install_signal_handlers(self) -> None:
        if os.name != "posix" or threading.current_thread() is not threading.main_thread():
            return
        if not _active:
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous = signal.getsignal(sig)
                if previous is not None and previous != signal.SIG_IGN:
                    _previous[sig] = signal.signal(sig, _interrupt_all)
        _active.add(self)

    def _remove_signal_handlers(self) -> None:
        if self not in _active:
            return
        _active.remove(self)
        if not _active:
            for sig, previous in _previous.items():
                if signal.getsignal(sig) is _interrupt_all:
                    signal.signal(sig, previous)
            _previous.clear()

    # -- nesting -----------------------------------------------------------------

    def _new_run(
        self,
        defn: LayerDefinition,
        *,
        parent: _Run | None,
        kind: str,
        origin: Mapping[str, Any],
        params: Mapping[str, Any] | None,
        targets: Mapping[str, Snapshot] | None,
        label: str,
        edge_budget: Any,
        key: str,
        prior: journal.RunLog | None,
    ) -> _Run:
        run_id = prior.id if prior is not None else f"{defn.name}-{next(self._ids)}"
        limits = merge_limits(defn.budget, edge_budget)
        account = (
            parent.account.child(run_id, limits)
            if parent is not None
            else Account(run_id, None, limits, self._warn)
        )
        if prior is not None:
            account.self_usage.update(prior.usage)
            account.subtree_usage.update(prior.subtree_usage)
        run = _Run(
            self,
            run_id,
            defn,
            parent,
            account,
            kind=kind,
            origin=origin,
            params={**defn.params, **(params or {})} if prior is None else prior.params,
            targets=targets if prior is None else prior.targets,
            label=label,
            key=key,
            prior=prior,
        )
        self.runs[run_id] = run
        return run

    async def run_child(
        self,
        parent: _Run,
        name: str,
        *,
        kind: str,
        origin: Mapping[str, Any],
        targets: Mapping[str, Snapshot] | None,
        params: Mapping[str, Any] | None,
        label: str,
    ) -> ChildView:
        inner = parent.defn.inner.get(name)
        if inner is None:
            raise KeyError(f"layer {parent.defn.name!r} declares no inner layer {name!r}")
        policy = inner.policy
        if targets and "targets" not in policy.mutate:
            raise PermissionError(
                f"edge {parent.defn.name}->{name} does not allow target overrides"
            )
        if params and "params" not in policy.mutate:
            raise PermissionError(f"edge {parent.defn.name}->{name} does not allow param overrides")
        key = journal.run_key(parent.id, kind, origin, label, inner.definition.name)
        prior = self.journal.by_key(key)
        if prior is not None and prior.done:
            result = prior.result()
            parent.emit("child.reused", child=prior.id, key=key)
            return project(result, policy.observe)
        if prior is None:
            by_id = parent.by_id
            step = origin.get("step")
            if step is None and origin.get("candidate") in by_id:
                step = by_id[origin["candidate"]].step
            parent.charge({"child_runs": 1}, source=f"child:{name}", step=step)
        child = self._new_run(
            inner.definition,
            parent=parent,
            kind=kind,
            origin=origin,
            params=params,
            targets=targets,
            label=label,
            edge_budget=policy.budget,
            key=key,
            prior=prior,
        )
        parent.children.append(child)
        result = await child.start()
        return project(result, policy.observe)

    def _warn(self, run_id: str, dimension: str, used: float, limit: float) -> None:
        self.store.emit("budget.warning", run=run_id, dimension=dimension, used=used, limit=limit)


def project(result: RunResult, observe: frozenset[str]) -> ChildView:
    """Caller-visible projection of a child RunResult (NestingPolicy.observe)."""
    fields: dict[str, Any] = {}
    if "status" in observe:
        fields["status"] = result.status
        fields["error"] = result.error
    if "steps" in observe:
        fields["steps"] = result.steps
    if "retained" in observe:
        fields["retained"] = list(result.retained)
        fields["retained_targets"] = dict(result.retained_targets)
    if "x" in observe:
        fields["x"] = {
            cid: {s: dict(r.metrics) for s, r in recs.items()} for cid, recs in result.x.items()
        }
        fields["objective_x"] = dict(result.objective_x)
    if "y" in observe:
        fields["y"] = {
            cid: {s: dict(r.metrics) for s, r in recs.items()} for cid, recs in result.y.items()
        }
        fields["objective_y"] = dict(result.objective_y)
    if "cost" in observe:
        fields["cost"] = dict(result.cost)
    if "outputs" in observe:
        fields["outputs"] = dict(result.outputs)
    return ChildView(result.run_id, result.layer, fields)


class _Run:
    """Internal state of one LayerRun. Never handed to user code directly."""

    def __init__(
        self,
        sched: Experiment,
        run_id: str,
        defn: LayerDefinition,
        parent: _Run | None,
        account: Account,
        *,
        kind: str,
        origin: Mapping[str, Any],
        params: Mapping[str, Any],
        targets: Mapping[str, Snapshot] | None,
        label: str,
        key: str,
        prior: journal.RunLog | None,
    ) -> None:
        self.sched, self.id, self.defn, self.parent, self.account = (
            sched,
            run_id,
            defn,
            parent,
            account,
        )
        self.store = sched.store
        self.kind, self.origin, self.params, self.label = kind, dict(origin), dict(params), label
        self.key, self.prior = key, prior
        self.depth: int = 0 if parent is None else parent.depth + 1
        self.base: dict[str, Snapshot] = {}
        for name, value in defn.targets.items():
            self.base[name] = value if isinstance(value, Snapshot) else _snapshot(self.store, value)
        for name, snap in (targets or {}).items():
            if name not in self.base:
                raise KeyError(f"layer {defn.name!r} has no target {name!r}")
            self.base[name] = snap
        self.method: Method | None = None
        self.candidates: list[CommittedCandidate] = []
        self.by_id: dict[str, CommittedCandidate] = {}
        self.x: dict[str, dict[str, EvaluationRecord]] = {}
        self.y: dict[str, dict[str, EvaluationRecord]] = {}
        self.views: list[FeedbackView] = []
        self.x_tasks: dict[str, asyncio.Task[None]] = {}
        self.y_tasks: dict[str, asyncio.Task[None]] = {}
        self.exec_tasks: dict[str, asyncio.Task[Any]] = {}
        self.sync_calls: set[asyncio.Task[Any]] = set()
        self.closing = False
        self.exec_logged: dict[str, Snapshot] = dict(prior.executions) if prior else {}
        self.outputs: dict[str, Any] = {}
        self.steps = 0
        self.exhausted: BudgetExceeded | None = None
        self.children: list[_Run] = []
        self.child_calls: dict[str, int] = {}  # origin key -> calls so far (stable keys)
        self._sem = asyncio.Semaphore(max(1, defn.controls.eval_concurrency))

    # -- events and usage --------------------------------------------------------

    def emit(self, type_: str, **fields: Any) -> None:
        self.store.emit(type_, run=self.id, layer=self.defn.name, depth=self.depth, **fields)

    def charge(
        self,
        usage: Mapping[str, float],
        *,
        source: str = "",
        sealed: bool = False,
        **detail: Any,
    ) -> None:
        """Record and enforce usage. From a worker thread, runs on the event loop."""
        loop = self.sched._loop
        if loop is not None and loop.is_running():
            try:
                on_loop = asyncio.get_running_loop() is loop
            except RuntimeError:
                on_loop = False
            if not on_loop:
                asyncio.run_coroutine_threadsafe(
                    self._charge_on_loop(usage, source, sealed, detail), loop
                ).result()
                return
        self._charge(usage, source=source, sealed=sealed, detail=detail)

    async def _charge_on_loop(
        self, usage: Mapping[str, float], source: str, sealed: bool, detail: dict[str, Any]
    ) -> None:
        self._charge(usage, source=source, sealed=sealed, detail=detail)

    def _charge(
        self,
        usage: Mapping[str, float],
        *,
        source: str,
        sealed: bool,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        clean = {k: float(v) for k, v in usage.items() if v}
        if not clean:
            return
        self.emit("usage", amounts=clean, source=source, sealed=sealed, **dict(detail or {}))
        started = time.perf_counter()
        try:
            self.account.charge(clean)
        except BudgetExceeded as exc:
            for violation in (exc, *exc.ancestors):
                self.sched.runs[violation.run_id]._exhaust(violation)
            raise
        finally:
            self.sched.ledger_s += time.perf_counter() - started

    def _exhaust(self, exc: BudgetExceeded) -> None:
        if self.exhausted is not None:
            return
        self.exhausted = exc
        self.emit("budget.exhausted", dimension=exc.dimension, message=str(exc))
        # A child's cleanup can itself incur charges. Let settlement finish.
        if not self.closing and self.task is not None and self.task is not asyncio.current_task():
            if not self.task.cancelling():
                self.task.cancel()

    def _expire(self, limit: float) -> None:
        elapsed = time.monotonic() - self.account.started
        self._exhaust(BudgetExceeded(self.id, "wall_seconds", elapsed, limit))

    def next_call(self, origin: Mapping[str, Any]) -> int:
        k = journal.dumps(sorted(origin.items()))
        n = self.child_calls.get(k, 0) + 1
        self.child_calls[k] = n
        return n

    # -- lifecycle ---------------------------------------------------------------

    task: asyncio.Task[RunResult] | None = None

    async def start(self) -> RunResult:
        self.task = asyncio.ensure_future(self._main())
        try:
            return await asyncio.shield(self.task)
        except asyncio.CancelledError:
            # Our caller was cancelled: cancel this run (and its subtree) too.
            if not self.task.cancelling():
                self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            raise

    async def _main(self) -> RunResult:
        defn = self.defn
        if self.prior is not None:
            self.emit("run.resumed", from_step=self.prior.last_committed_step)
        else:
            self.emit(
                "run.started",
                parent=self.parent.id if self.parent else None,
                kind=self.kind,
                key=self.key,
                origin=self.origin,
                label=self.label,
                level=defn.level(),
                params=self.params,
                targets={k: v for k, v in self.base.items()},
                budget={
                    k: {"amount": v.amount, "mode": v.mode} for k, v in self.account.limits.items()
                },
                goal=defn.goal,
            )
        status: RunStatus = "completed"
        error: str | None = None
        deadline = None
        wall = self.account.limits.get("wall_seconds")
        try:
            self.account.check()
            if wall is not None and wall.mode == "hard":
                remaining = wall.amount - (time.monotonic() - self.account.started)
                deadline = asyncio.get_running_loop().call_later(
                    remaining, self._expire, wall.amount
                )
            assert defn.method is not None
            self.method = defn.method()
            if hasattr(self.method, "initialize"):
                await self.method.initialize(RunContext(self))
            first, stopped = 1, False
            if self.prior is not None:
                first, stopped = await self._restore(self.prior)
            if stopped:
                status = "stopped"
            else:
                for step in range(first, defn.controls.max_steps + 1):
                    if await self._step(step):
                        status = "stopped"
                        break
            await self._drain()
            if hasattr(self.method, "finalize"):
                await self.method.finalize(RunContext(self))
            # A failed evaluator may leave a shielded execution or child without a waiter.
            await self._cancel_pending()
            self.account.check()
        except asyncio.CancelledError:
            await self._cancel_pending()
            if self.sched.interrupted:
                self.emit("run.finished", status="cancelled", interrupted=True, steps=self.steps)
                if self.parent is None:
                    asyncio.current_task().uncancel()  # type: ignore[union-attr]
                    return self._result("cancelled", "interrupted", score=False)
                raise
            if self.exhausted is None and not self._in_exhausted_subtree():
                self.emit("run.finished", status="cancelled", steps=self.steps)
                raise
            asyncio.current_task().uncancel()  # type: ignore[union-attr]
            status = "budget_exhausted"
            error = str(self.exhausted) if self.exhausted else "ancestor budget exhausted"
        except BudgetExceeded as exc:
            if exc.run_id == self.id:
                self._exhaust(exc)
            await self._cancel_pending()
            status = "budget_exhausted"
            error = str(exc)
        except Exception as exc:  # noqa: BLE001 - recorded with full traceback
            await self._cancel_pending()
            status, error = "failed", f"{type(exc).__name__}: {exc}"
            self.emit("run.error", error=error, traceback=traceback.format_exc())
        finally:
            if deadline is not None:
                deadline.cancel()
        if self.exhausted is not None:
            status, error = "budget_exhausted", str(self.exhausted)
        try:
            result = self._result(status, error)
        except Exception as exc:  # User-supplied objectives and retention policies can fail.
            status, error = "failed", f"{type(exc).__name__}: {exc}"
            self.emit("run.error", error=error, traceback=traceback.format_exc())
            result = self._result(status, error, score=False)
        self.emit(
            "run.finished",
            status=status,
            error=error,
            steps=self.steps,
            retained=list(result.retained),
            objective_x=dict(result.objective_x),
            objective_y=dict(result.objective_y),
            cost=dict(result.cost),
            outputs=journal.encode(self.outputs),
        )
        return result

    async def _restore(self, prior: journal.RunLog) -> tuple[int, bool]:
        """Rebuild committed state from the log; return (next step, stop)."""
        # Steps without a step.committed marker were cut off mid-commit: void.
        last = prior.last_committed_step
        self.candidates = list(prior.candidates)
        self.by_id = {c.id: c for c in self.candidates}
        self.outputs.update(prior.outputs)
        keep = self.by_id.keys()
        self.x = {cid: dict(recs) for cid, recs in prior.x.items() if cid in keep}
        self.y = {cid: dict(recs) for cid, recs in prior.y.items() if cid in keep}
        self.views = [v for v in prior.views if v.candidate_id in keep]
        released = {v.candidate_id for v in self.views}
        self.steps = last
        load_state = getattr(self.method, "load_state", None)
        snap = prior.checkpoint_at(last)
        if snap is not None and callable(load_state):
            load_state(self.store.read_json(snap))
        for cand in self.candidates:
            if self.defn.x and cand.id not in released:
                missing = set(self.defn.x) - set(self.x.get(cand.id, {})) - prior.x_failed[cand.id]
                self.x_tasks[cand.id] = asyncio.ensure_future(
                    self._evaluate(cand, "x", only=missing)
                )
            if self.defn.y:
                missing = set(self.defn.y) - set(self.y.get(cand.id, {})) - prior.y_failed[cand.id]
                if missing:
                    self.y_tasks[cand.id] = asyncio.ensure_future(
                        self._evaluate(cand, "y", only=missing)
                    )
        if self.defn.controls.await_x:
            pending = [
                t for cid, t in self.x_tasks.items() if cid.startswith(f"{self.id}/s{last}/")
            ]
            if pending:
                await asyncio.gather(*pending)
        stop_when = self.defn.controls.stop_when
        stop = prior.committed.get(last, False) or bool(
            last and stop_when and stop_when(list(self.views))
        )
        return last + 1, stop

    def _in_exhausted_subtree(self) -> bool:
        node = self.parent
        while node is not None:
            if node.exhausted is not None:
                return True
            node = node.parent
        return False

    async def _step(self, step: int) -> bool:
        """Run one Method step; return True if the run should stop."""
        self.steps = step
        self.emit("step.started", step=step)
        self.charge({"steps": 1}, source="step", step=step)
        assert self.method is not None
        result = await self.method.step(StepContext(self, step))
        if isinstance(result, Abort):
            self._auto_checkpoint(step)
            self.emit(
                "step.committed",
                step=step,
                stop=result.stop,
                candidates=[],
                outputs=journal.encode(self.outputs),
            )
            self.emit("step.finished", step=step, aborted=result.reason)
            return result.stop
        if not isinstance(result, Commit):
            raise TypeError(f"Method.step must return Commit or Abort, got {type(result).__name__}")
        # Order matters for crash safety: checkpoint, then candidates, then the
        # step.committed marker. Only marked steps count as committed on resume.
        self._auto_checkpoint(step)
        committed = self._commit(step, result)
        self.emit(
            "step.committed",
            step=step,
            stop=result.stop,
            candidates=[c.id for c in committed],
            outputs=journal.encode(self.outputs),
        )
        if self.defn.controls.await_x:
            pending = [self.x_tasks[c.id] for c in committed if c.id in self.x_tasks]
            if pending:
                await asyncio.gather(*pending)
        self.emit(
            "step.finished",
            step=step,
            candidates=[c.id for c in committed],
            summary=dict(result.summary),
        )
        stop_when = self.defn.controls.stop_when
        return result.stop or bool(stop_when and stop_when(list(self.views)))

    def _auto_checkpoint(self, step: int) -> None:
        state_fn = getattr(self.method, "state", None)
        if not callable(state_fn):
            return
        state = state_fn()
        if state is not None:
            self.emit("checkpoint", step=step, state=self.store.put_json(state), auto=True)

    def _commit(self, step: int, commit: Commit) -> list[CommittedCandidate]:
        out: list[CommittedCandidate] = []
        flagged = [c for c in commit.candidates if c.main]
        if len(flagged) > 1:
            raise ValueError("a commit can have at most one main candidate")
        single = len(commit.candidates) == 1
        for index, cand in enumerate(commit.candidates):
            targets = {**self.base, **dict(cand.targets)}
            unknown = set(cand.targets) - set(self.base)
            if unknown:
                raise KeyError(f"candidate changes undeclared targets: {sorted(unknown)}")
            for name, snap in cand.targets.items():
                if not isinstance(snap, Snapshot):
                    raise TypeError(f"candidate target {name!r} must be a Snapshot")
            for name, check in self.defn.mutation_boundary.items():
                if name in cand.targets:
                    violation = check(self.base[name], cand.targets[name])
                    if violation:
                        raise ValueError(
                            f"target {name!r} violates its mutation boundary: {violation}"
                        )
            cc = CommittedCandidate(
                id=f"{self.id}/s{step}/c{index}",
                run_id=self.id,
                step=step,
                index=index,
                targets=targets,
                name=cand.name or f"c{index}",  # stable across steps: one curve per slot
                parents=tuple(cand.parents),
                metadata=dict(cand.metadata),
                main=cand.main or single,
            )
            # Validate nested metadata with the same encoder used by the journal.
            event_json(cc.to_json())
            out.append(cc)
        # A rejected batch must not expose a prefix to observers or evaluators.
        for cc in out:
            self.candidates.append(cc)
            self.by_id[cc.id] = cc
            self.emit("commit", step=step, candidate=cc.to_json())
            if self.defn.x:
                self.x_tasks[cc.id] = asyncio.ensure_future(self._evaluate(cc, "x"))
            if self.defn.y:
                self.y_tasks[cc.id] = asyncio.ensure_future(self._evaluate(cc, "y"))
        return out

    async def _evaluate(
        self, cand: CommittedCandidate, role: str, *, only: set[str] | None = None
    ) -> None:
        suites = self.defn.x if role == "x" else self.defn.y
        existing = (self.x if role == "x" else self.y).get(cand.id, {})
        records: dict[str, EvaluationRecord] = dict(existing)
        sealed = role == "y"
        todo = {n: e for n, e in suites.items() if only is None or n in only}
        async with self._sem:

            async def one(name: str, evaluator: Any) -> None:
                self.emit("eval.started", candidate=cand.id, role=role, suite=name, sealed=sealed)
                try:
                    record = await evaluator.evaluate(cand, EvalContext(self, cand, role, name))
                    if not all(math.isfinite(value) for value in record.metrics.values()):
                        raise ValueError("evaluation metrics must be finite")
                except (asyncio.CancelledError, BudgetExceeded):
                    raise
                except Exception as exc:  # noqa: BLE001
                    self.emit(
                        "eval.failed",
                        candidate=cand.id,
                        role=role,
                        suite=name,
                        sealed=sealed,
                        error=f"{type(exc).__name__}: {exc}",
                        traceback=traceback.format_exc(),
                    )
                    return
                records[name] = record
                self.charge(
                    {"evaluations": 1},
                    source=f"eval:{role}:{name}",
                    sealed=sealed,
                    step=cand.step,
                    candidate=cand.id,
                )
                self.emit(
                    "eval.finished",
                    candidate=cand.id,
                    role=role,
                    suite=name,
                    sealed=sealed,
                    record=record.to_json(),
                )

            await asyncio.gather(*(one(n, e) for n, e in todo.items()))
        (self.x if role == "x" else self.y)[cand.id] = records
        if role == "x":
            failed = len(records) < len(suites)
            payload = self.defn.feedback(cand, records) if records else {}
            view = FeedbackView(cand.id, cand.step, payload, failed=failed)
            self.views.append(view)
            self.emit(
                "feedback.released",
                candidate=cand.id,
                step=cand.step,
                failed=failed,
                payload=payload,
            )

    async def execution(self, cand: CommittedCandidate) -> Any:
        """Shared execution of a candidate (one run, many evaluators)."""
        if self.defn.execute is None:
            raise RuntimeError(f"layer {self.defn.name!r} declares no Executor")
        if cand.id in self.exec_logged:
            return journal.decode(self.store.read_json(self.exec_logged[cand.id]))
        if cand.id not in self.exec_tasks:
            self.exec_tasks[cand.id] = asyncio.ensure_future(self._execute(cand))
        return await asyncio.shield(self.exec_tasks[cand.id])

    async def _execute(self, cand: CommittedCandidate) -> Any:
        assert self.defn.execute is not None
        self.emit("execution.started", candidate=cand.id)
        started = time.monotonic()
        try:
            result = await self.defn.execute.execute(
                cand, EvalContext(self, cand, "exec", "execute")
            )
        except (asyncio.CancelledError, BudgetExceeded):
            raise
        except Exception as exc:
            self.emit(
                "execution.failed",
                candidate=cand.id,
                error=f"{type(exc).__name__}: {exc}",
                traceback=traceback.format_exc(),
            )
            raise
        snap = self.store.put_json(journal.encode(result))
        self.exec_logged[cand.id] = snap
        self.emit(
            "execution.finished",
            candidate=cand.id,
            result=snap,
            sealed=True,
            duration_s=round(time.monotonic() - started, 3),
        )
        return result

    async def _drain(self) -> None:
        tasks = [*self.x_tasks.values(), *self.y_tasks.values()]
        if tasks:
            await asyncio.gather(*tasks)

    async def _cancel_pending(self) -> None:
        """Cancel unfinished evaluations and child runs; retrieve every outcome."""
        self.closing = True
        tasks: list[asyncio.Future[Any]] = [*self.x_tasks.values(), *self.y_tasks.values()]
        tasks += list(self.exec_tasks.values())
        tasks += list(self.sync_calls)
        tasks += [c.task for c in self.children if c.task is not None]
        for t in tasks:
            if not t.done() and not (isinstance(t, asyncio.Task) and t.cancelling()):
                t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _result(self, status: RunStatus, error: str | None, *, score: bool = True) -> RunResult:
        defn = self.defn
        ox = {
            c.id: (
                defn.objective_x(self.x[c.id])
                if score and defn.objective_x and self.x.get(c.id)
                else None
            )
            for c in self.candidates
        }
        oy = {
            c.id: (
                defn.objective_y(self.y[c.id])
                if score and defn.objective_y and self.y.get(c.id)
                else None
            )
            for c in self.candidates
        }
        retained: list[str] = []
        for objectives in (ox, oy):
            for cid, value in objectives.items():
                if value is not None and not math.isfinite(value):
                    objectives[cid] = None
        if score and defn.y and status in ("completed", "stopped"):
            scored = [Scored(c, oy[c.id]) for c in self.candidates]
            retained = list(defn.retention(scored, None))
            self.emit(
                "retention",
                sealed=True,
                considered=[c.id for c in self.candidates],
                objective_y=oy,
                retained=retained,
            )
        retained_targets = dict(self.by_id[retained[0]].targets) if retained else {}
        return RunResult(
            run_id=self.id,
            layer=defn.name,
            status=status,
            steps=self.steps,
            candidates=list(self.candidates),
            x=dict(self.x),
            y=dict(self.y),
            objective_x=ox,
            objective_y=oy,
            retained=retained,
            retained_targets=retained_targets,
            cost=dict(self.account.subtree_usage),
            outputs=dict(self.outputs),
            error=error,
        )


def _snapshot(store: Store, value: Any) -> Snapshot:
    """Initial target values: a {path: str|bytes} mapping marked as a tree, or JSON."""
    if isinstance(value, TreeValue):
        return store.put_tree(value.files)
    return store.put_json(value)


class TreeValue:
    """Marks an initial target value as a file tree: ``TreeValue({"a.md": "..."})``."""

    def __init__(self, files: Mapping[str, bytes | str]) -> None:
        self.files = dict(files)


def run(
    definition: LayerDefinition,
    root: str | Path,
    *,
    models: Mapping[str, ModelProvider] | None = None,
    params: Mapping[str, Any] | None = None,
    resume: bool = False,
) -> RunResult:
    """Synchronous convenience wrapper."""
    return asyncio.run(
        Experiment(root, models=models).run(definition, params=params, resume=resume)
    )
