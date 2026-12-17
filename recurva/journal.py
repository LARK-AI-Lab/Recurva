"""Rebuild run state from an experiment's event log (for resume).

The log is the single source of truth. For every LayerRun it yields what was
committed, evaluated, released and checkpointed, so an interrupted (or
crashed) experiment can continue from its last committed Step, and a finished
child run can be reused instead of re-executed.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import rfc8785

from .store import Snapshot
from .types import CommittedCandidate, EvaluationRecord, FeedbackView, RunResult


def run_key(
    parent: str | None, kind: str, origin: Mapping[str, Any], label: str, layer: str
) -> str:
    """Deterministic identity of a child invocation (stable across processes)."""
    return rfc8785.dumps([parent, kind, dict(origin), label, layer]).decode("utf-8")


def encode(value: Any) -> Any:
    """JSON-safe encoding that keeps Snapshot types (for outputs in the log)."""
    if isinstance(value, Snapshot):
        return {"$snapshot": value.to_json()}
    if isinstance(value, Mapping):
        return {str(k): encode(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [encode(v) for v in value]
    return value


def decode(value: Any) -> Any:
    if isinstance(value, dict):
        if set(value) == {"$snapshot"}:
            return Snapshot.from_json(value["$snapshot"])
        return {k: decode(v) for k, v in value.items()}
    if isinstance(value, list):
        return [decode(v) for v in value]
    return value


def record_from_json(value: Mapping[str, Any]) -> EvaluationRecord:
    return EvaluationRecord(
        metrics={k: float(v) for k, v in value.get("metrics", {}).items()},
        cases=list(value.get("cases", [])),
        diagnostics=dict(value.get("diagnostics", {})),
        artifacts={k: Snapshot.from_json(v) for k, v in value.get("artifacts", {}).items()},
    )


def candidate_from_json(value: Mapping[str, Any]) -> CommittedCandidate:
    return CommittedCandidate(
        id=value["id"],
        run_id=value["run_id"],
        step=int(value["step"]),
        index=int(value["index"]),
        targets={k: Snapshot.from_json(v) for k, v in value["targets"].items()},
        name=value["name"],
        parents=tuple(value.get("parents", [])),
        metadata=dict(value.get("metadata", {})),
        main=bool(value.get("main", False)),
    )


@dataclass
class RunLog:
    id: str
    layer: str
    parent: str | None
    kind: str
    key: str
    label: str
    params: dict[str, Any]
    targets: dict[str, Snapshot]
    candidates: list[CommittedCandidate] = field(default_factory=list)
    committed: dict[int, bool] = field(default_factory=dict)  # step -> stop requested
    x: dict[str, dict[str, EvaluationRecord]] = field(default_factory=lambda: defaultdict(dict))
    y: dict[str, dict[str, EvaluationRecord]] = field(default_factory=lambda: defaultdict(dict))
    x_failed: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    y_failed: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    views: list[FeedbackView] = field(default_factory=list)
    checkpoints: dict[int, Snapshot] = field(default_factory=dict)  # step -> Method state
    executions: dict[str, Snapshot] = field(default_factory=dict)  # candidate -> result
    usage: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    subtree_usage: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    outputs: dict[str, Any] = field(default_factory=dict)
    finished: dict[str, Any] | None = None

    @property
    def done(self) -> bool:
        """Finished for good (an interrupted run is resumable, not done)."""
        return self.finished is not None and not self.finished.get("interrupted", False)

    @property
    def last_committed_step(self) -> int:
        return max(self.committed, default=0)

    def checkpoint_at(self, step: int) -> Snapshot | None:
        """Latest Method checkpoint taken at or before ``step``."""
        steps = [s for s in self.checkpoints if s <= step]
        return self.checkpoints[max(steps)] if steps else None

    def result(self) -> RunResult:
        fin = self.finished or {}
        retained = list(fin.get("retained", []))
        by_id = {c.id: c for c in self.candidates}
        return RunResult(
            run_id=self.id,
            layer=self.layer,
            status=fin.get("status", "cancelled"),
            steps=int(fin.get("steps", self.last_committed_step)),
            candidates=list(self.candidates),
            x={k: dict(v) for k, v in self.x.items()},
            y={k: dict(v) for k, v in self.y.items()},
            objective_x=dict(fin.get("objective_x", {})),
            objective_y=dict(fin.get("objective_y", {})),
            retained=retained,
            retained_targets=dict(by_id[retained[0]].targets)
            if retained and retained[0] in by_id
            else {},
            cost=dict(fin.get("cost", {})),
            outputs=decode(fin.get("outputs", {})),
            error=fin.get("error"),
        )


@dataclass
class Journal:
    runs: dict[str, RunLog]
    max_id: int

    def __post_init__(self) -> None:
        self._by_key = {run.key: run for run in self.runs.values()}

    def by_key(self, key: str) -> RunLog | None:
        return self._by_key.get(key)

    def root(self, layer: str) -> RunLog | None:
        roots = [r for r in self.runs.values() if r.parent is None and r.layer == layer]
        return roots[-1] if roots else None


def load(events: Iterable[Mapping[str, Any]]) -> Journal:
    runs: dict[str, RunLog] = {}
    pending: dict[str, list[CommittedCandidate]] = defaultdict(list)
    max_id = 0
    for ev in events:
        t, rid = ev.get("type"), str(ev.get("run") or "")
        if t == "run.started":
            max_id = max(max_id, _id_number(rid))
            runs[rid] = RunLog(
                id=rid,
                layer=ev["layer"],
                parent=ev.get("parent"),
                kind=ev.get("kind", ""),
                key=ev.get("key", ""),
                label=ev.get("label", ""),
                params=dict(ev.get("params", {})),
                targets={k: Snapshot.from_json(v) for k, v in ev.get("targets", {}).items()},
            )
            continue
        log = runs.get(rid) if rid else None
        if log is None:
            continue
        if t == "run.resumed":
            log.finished = None
        elif t == "step.started":
            # A retry supersedes any records written before the previous crash.
            pending[rid].clear()
            log.checkpoints.pop(int(ev["step"]), None)
        elif t == "commit":
            pending[rid].append(candidate_from_json(ev["candidate"]))
        elif t == "step.committed":
            log.candidates.extend(pending.pop(rid, []))
            log.outputs = decode(ev.get("outputs", {}))
            log.committed[int(ev["step"])] = bool(ev.get("stop", False))
        elif t == "eval.finished":
            (log.x if ev["role"] == "x" else log.y)[ev["candidate"]][ev["suite"]] = (
                record_from_json(ev["record"])
            )
        elif t == "eval.failed":
            # Keep the same empty per-candidate mapping as a live all-failed evaluation.
            (log.x if ev["role"] == "x" else log.y).setdefault(ev["candidate"], {})
            (log.x_failed if ev["role"] == "x" else log.y_failed)[ev["candidate"]].add(ev["suite"])
        elif t == "feedback.released":
            log.views.append(
                FeedbackView(
                    ev["candidate"], int(ev["step"]), ev.get("payload", {}), bool(ev.get("failed"))
                )
            )
        elif t == "execution.finished":
            log.executions[ev["candidate"]] = Snapshot.from_json(ev["result"])
        elif t == "checkpoint":
            log.checkpoints[int(ev["step"])] = Snapshot.from_json(ev["state"])
        elif t == "usage":
            for k, v in ev.get("amounts", {}).items():
                log.usage[k] += float(v)
        elif t == "run.finished":
            log.finished = dict(ev)
    # Parents always start before descendants. Roll up every real charge once,
    # including children that will never be invoked again during replay.
    for log in reversed(runs.values()):
        for k, amount in log.usage.items():
            log.subtree_usage[k] += amount
        if log.parent is not None:
            parent = runs[log.parent]
            for k, amount in log.subtree_usage.items():
                parent.subtree_usage[k] += amount
    return Journal(runs, max_id)


def _id_number(run_id: str) -> int:
    try:
        return int(str(run_id).rsplit("-", 1)[1])
    except (IndexError, ValueError):
        return 0


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)
