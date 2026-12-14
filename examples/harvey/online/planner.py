"""Pure, score-free k=1 task planning; native Method owns dispatch and recovery.

This module schedules no process or model.  Its stage inputs preserve the fixed
author release's independent invariant/domain proposals, finals-only adoption,
and same-domain earlier-task experience rule.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, replace
from pathlib import PurePosixPath

LAB_COMMIT = "38936c4f07aa20c84b79abff7b4ad82d1f5902a9"
HARNESS2_COMMIT = "6868817518876de8fd170c6a8354daca273b6191"
PHASES = (
    "reference",
    "propose_invariant",
    "propose_domain",
    "probe_invariant",
    "probe_domain",
    "compose",
    "final",
    "reflect",
)
_PROTECTED = {
    "criteria",
    "rubric",
    "scores",
    "score",
    "metrics",
    "judge",
    "judge_output",
    "n_passed",
    "all_pass",
    "partial",
    "expected_answer",
}


def digest(value):
    return (
        "sha256:"
        + hashlib.sha256(
            json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        ).hexdigest()
    )


def reference(value):
    if not isinstance(value, str) or len(value) != 71 or not value.startswith("sha256:"):
        raise ValueError("online artifact reference must be a content digest")
    try:
        bytes.fromhex(value[7:])
    except ValueError as exc:
        raise ValueError("invalid online artifact digest") from exc
    return value


def task_name(value):
    if not isinstance(value, str):
        raise ValueError("task id must be a string")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or len(path.parts) < 2
        or str(path) != value
        or any(p in (".", "..") for p in path.parts)
    ):
        raise ValueError("task id must be an exact relative manifest member")
    return value


def no_scores(value):
    """Reject score-bearing structural fields, without censoring document prose."""
    if isinstance(value, dict):
        if _PROTECTED.intersection(value):
            raise ValueError("score-bearing fields are forbidden in online state")
        for item in value.values():
            no_scores(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            no_scores(item)


@dataclass(frozen=True)
class StreamConfig:
    arm: str
    task_ids: tuple[str, ...]
    data_digest: str
    h0_ref: str
    source_digest: str
    order_digest: str

    def __post_init__(self):
        if not isinstance(self.task_ids, tuple):
            raise ValueError("task stream must be an immutable tuple")
        if self.arm not in ("base", "h2-rear-k1"):
            raise ValueError("unsupported online comparison arm")
        if not self.task_ids or len(set(self.task_ids)) != len(self.task_ids):
            raise ValueError("task stream must be nonempty and unique")
        for task in self.task_ids:
            task_name(task)
        for value in (self.data_digest, self.h0_ref, self.source_digest, self.order_digest):
            reference(value)
        if self.order_digest != digest(list(self.task_ids)):
            raise ValueError("task order digest mismatch")

    @property
    def identity(self):
        return digest(
            {
                "schema": "rear.harvey-online-config/v1",
                **asdict(self),
                "lab_commit": LAB_COMMIT,
                "harness2_commit": HARNESS2_COMMIT,
            }
        )


@dataclass(frozen=True)
class Record:
    phase: str
    outcome_ref: str
    harness_ref: str
    delivered: bool = False
    status: str = "ok"


@dataclass(frozen=True)
class Adoption:
    task_id: str
    cursor: int
    output_ref: str
    harness_ref: str


@dataclass(frozen=True)
class Experience:
    task_id: str
    cursor: int
    domain: str
    experience_ref: str
    adopted_output_ref: str
    harness_ref: str


@dataclass(frozen=True)
class State:
    configuration_id: str
    cursor: int = 0
    phase: str = "reference"
    records: tuple[Record, ...] = ()
    adopted: tuple[Adoption, ...] = ()
    experiences: tuple[Experience, ...] = ()
    failed_tasks: tuple[str, ...] = ()
    stopped_reason: str = ""

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, value):
        if not isinstance(value, dict) or set(value) != set(cls.__dataclass_fields__):
            raise ValueError("online state fields changed")
        no_scores(value)
        return cls(
            **{
                **value,
                "records": tuple(Record(**r) for r in value["records"]),
                "adopted": tuple(Adoption(**r) for r in value["adopted"]),
                "experiences": tuple(Experience(**r) for r in value["experiences"]),
                "failed_tasks": tuple(value["failed_tasks"]),
            }
        )


@dataclass(frozen=True)
class StagePlan:
    operation_key: str
    configuration_id: str
    cursor: int
    task_id: str
    phase: str
    mode: str
    harness_ref: str
    evidence_refs: tuple[str, ...]
    library_refs: tuple[str, ...]

    def to_dict(self):
        return asdict(self)


def initial_state(config):
    return State(configuration_id=config.identity)


def validate_state(config, state):
    if (
        state.configuration_id != config.identity
        or type(state.cursor) is not int
        or not 0 <= state.cursor <= len(config.task_ids)
    ):
        raise ValueError("online state configuration/cursor mismatch")
    if state.phase not in PHASES + ("done",):
        raise ValueError("online phase changed")
    if state.cursor == len(config.task_ids) and state.phase != "done":
        raise ValueError("completed stream must be done")
    if state.phase == "done" and state.cursor != len(config.task_ids):
        raise ValueError("premature done state")
    phases = [r.phase for r in state.records]
    expected = ("reference",) if config.arm == "base" else PHASES
    completed_count = 0 if state.phase == "done" else expected.index(state.phase)
    if phases != list(expected[:completed_count]):
        raise ValueError("online records are not the exact preceding phases")
    for record in state.records:
        reference(record.outcome_ref)
        reference(record.harness_ref)
        if type(record.delivered) is not bool:
            raise ValueError("invalid delivery observation")
        if (
            record.status not in ("ok", "fallback", "failed")
            or record.status == "failed"
            and record.delivered
        ):
            raise ValueError("invalid known stage status")
        if record.status == "fallback" and record.phase not in (
            "propose_invariant",
            "propose_domain",
            "compose",
        ):
            raise ValueError("Only an edit stage may inherit its input harness")
        if record.status == "failed" and record.phase not in ("probe_invariant", "probe_domain"):
            raise ValueError(
                "A known dead reference/final/reflection cannot remain an active task record"
            )
    seen = set()
    for adopted in state.adopted:
        if (
            adopted.cursor in seen
            or not 0 <= adopted.cursor < len(config.task_ids)
            or adopted.cursor > state.cursor
            or config.task_ids[adopted.cursor] != adopted.task_id
        ):
            raise ValueError("adoption task lineage mismatch")
        if adopted.cursor == state.cursor and state.phase != "reflect":
            raise ValueError("current output can only be adopted before reflection")
        seen.add(adopted.cursor)
        reference(adopted.output_ref)
        reference(adopted.harness_ref)
    for entry in state.experiences:
        if (
            not 0 <= entry.cursor < state.cursor
            or config.task_ids[entry.cursor] != entry.task_id
            or entry.domain != entry.task_id.split("/", 1)[0]
        ):
            raise ValueError("future or unrelated task experience")
        matches = [
            a
            for a in state.adopted
            if a.cursor == entry.cursor
            and a.output_ref == entry.adopted_output_ref
            and a.harness_ref == entry.harness_ref
        ]
        if len(matches) != 1:
            raise ValueError("experience lacks exact adopted output lineage")
        reference(entry.experience_ref)
    if len({entry.cursor for entry in state.experiences}) != len(state.experiences):
        raise ValueError("duplicate task experience")
    if (
        len(set(state.failed_tasks)) != len(state.failed_tasks)
        or any(task not in config.task_ids[: state.cursor] for task in state.failed_tasks)
        or set(state.failed_tasks) & {a.task_id for a in state.adopted}
    ):
        raise ValueError("failed task lineage mismatch")
    if config.arm == "base" and state.experiences:
        raise ValueError("base arm cannot use an experience library")
    return state


def next_stage(config, state):
    validate_state(config, state)
    if state.phase == "done" or state.stopped_reason:
        return None
    return _phase_plan(config, state, state.phase, {r.phase: r for r in state.records})


def branch_plan(config, state, branch, proposal=None):
    """INV and DOM each start from the reference, and probe only their own edit."""
    validate_state(config, state)
    if branch not in ("invariant", "domain") or state.phase != "propose_invariant":
        raise ValueError("Harvey parallel candidates require a completed reference")
    records = {r.phase: r for r in state.records}
    phase = f"propose_{branch}"
    if proposal is not None:
        if proposal.phase != phase:
            raise ValueError("Probe received the other branch's proposal")
        records[phase] = proposal
        phase = f"probe_{branch}"
    return _phase_plan(config, state, phase, records)


def _phase_plan(config, state, phase, records):
    task_id = config.task_ids[state.cursor]
    evidence = ()
    harness = config.h0_ref
    if phase in ("propose_invariant", "propose_domain"):
        evidence = (records["reference"].outcome_ref,)
    elif phase == "probe_invariant":
        harness = records["propose_invariant"].harness_ref
    elif phase == "probe_domain":
        harness = records["propose_domain"].harness_ref
    elif phase == "compose":
        evidence = tuple(
            records[p].outcome_ref
            for p in (
                "reference",
                "propose_invariant",
                "propose_domain",
                "probe_invariant",
                "probe_domain",
            )
        )
    elif phase == "final":
        harness = records["compose"].harness_ref
    elif phase == "reflect":
        evidence = tuple(r.outcome_ref for r in state.records)
        harness = records["final"].harness_ref
    domain = task_id.split("/", 1)[0]
    # The authoring context may consult the library; rollout agents still run
    # only their current harness and task.  In particular H0 references never
    # receive accumulated experience as an extra task input.
    library = (
        tuple(e.experience_ref for e in state.experiences if e.domain == domain)
        if phase in ("propose_invariant", "propose_domain", "compose")
        else ()
    )
    body = {
        "configuration_id": config.identity,
        "cursor": state.cursor,
        "task_id": task_id,
        "phase": phase,
        "harness_ref": harness,
        "evidence_refs": evidence,
        "library_refs": library,
    }
    return StagePlan(
        operation_key=digest(body),
        mode="rollout"
        if phase in ("reference", "probe_invariant", "probe_domain", "final")
        else "improve",
        **body,
    )


def _advance_task(config, state):
    cursor = state.cursor + 1
    return replace(
        state,
        cursor=cursor,
        phase="done" if cursor == len(config.task_ids) else "reference",
        records=(),
    )


def consume(config, state, outcome):
    """Consume an already-authorized native effect observation, exactly once.

    Outcome refs are immutable published artifacts. The native bridge verifies
    their actual content and scope before calling this pure transition.
    """
    plan = next_stage(config, state)
    record = outcome_record(plan, outcome)
    if record is None:
        return replace(state, stopped_reason="unknown:" + plan.operation_key)
    new = replace(state, records=state.records + (record,))
    # Author run_task stops only this task when every reference execution is
    # dead (k=1 means this one reference). Dead probes remain usable negative
    # evidence for composition; they never become an adopted output.
    if plan.phase == "reference" and outcome["status"] == "failed":
        return _advance_task(
            config, replace(new, failed_tasks=state.failed_tasks + (plan.task_id,))
        )
    if config.arm == "base" or plan.phase == "final":
        if not outcome["delivered"]:
            return _advance_task(
                config, replace(new, failed_tasks=state.failed_tasks + (plan.task_id,))
            )
        new = replace(
            new,
            adopted=state.adopted
            + (Adoption(plan.task_id, state.cursor, record.outcome_ref, record.harness_ref),),
        )
        if config.arm == "base":
            return _advance_task(config, new)
        return replace(new, phase="reflect")
    if plan.phase == "reflect":
        if not outcome["delivered"]:
            return _advance_task(config, new)
        adopted = next(a for a in state.adopted if a.cursor == state.cursor)
        experience = Experience(
            plan.task_id,
            state.cursor,
            plan.task_id.split("/", 1)[0],
            record.outcome_ref,
            adopted.output_ref,
            adopted.harness_ref,
        )
        return _advance_task(config, replace(new, experiences=state.experiences + (experience,)))
    return replace(new, phase=PHASES[PHASES.index(plan.phase) + 1])


def outcome_record(plan, outcome):
    fields = {
        "operation_key",
        "task_id",
        "phase",
        "status",
        "outcome_ref",
        "harness_ref",
        "delivered",
    }
    if plan is None or not isinstance(outcome, dict) or set(outcome) != fields:
        raise ValueError("online outcome fields or stage changed")
    no_scores(outcome)
    if (
        outcome["operation_key"] != plan.operation_key
        or outcome["task_id"] != plan.task_id
        or outcome["phase"] != plan.phase
    ):
        raise ValueError("online outcome belongs to another task or stage")
    if (
        outcome["status"] not in ("ok", "fallback", "failed", "unknown")
        or type(outcome["delivered"]) is not bool
    ):
        raise ValueError("invalid online outcome status")
    reference(outcome["outcome_ref"])
    reference(outcome["harness_ref"])
    if (plan.mode == "rollout" or plan.phase == "reflect") and outcome[
        "harness_ref"
    ] != plan.harness_ref:
        raise ValueError("rollout harness changed")
    if outcome["status"] == "unknown":
        return None
    if outcome["status"] == "failed" and outcome["delivered"]:
        raise ValueError("failed stage cannot claim a deliverable")
    if outcome["status"] == "failed" and plan.mode == "improve" and plan.phase != "reflect":
        raise ValueError("known failed proposal must inherit its input harness as fallback")
    if outcome["status"] == "fallback" and (
        plan.mode != "improve" or outcome["harness_ref"] != plan.harness_ref
    ):
        raise ValueError("proposal fallback must retain its exact input harness")
    return Record(
        plan.phase,
        outcome["outcome_ref"],
        outcome["harness_ref"],
        outcome["delivered"],
        outcome["status"],
    )
