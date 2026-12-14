"""Run Harvey's original score-blind k=1 transitions on the team's two Recurva layers."""

import json
from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
from pathlib import Path

from examples.harvey.paths import store_path
from recurva import (
    Abort,
    Candidate,
    Commit,
    Controls,
    EvaluationRecord,
    Experiment,
    InnerLayer,
    LayerDefinition,
    MethodBase,
    NestingPolicy,
    Snapshot,
    retain_none,
)

from .online.data import file_digest, load_actor_task
from .online.feedback import validate_feedback, validate_harness
from .online.planner import (
    State,
    branch_plan,
    consume,
    digest,
    initial_state,
    next_stage,
    outcome_record,
    validate_state,
)

SPLIT_SHA256 = "393f28d45c61fbfa839b067e047b0b834f8edbd41f0306a21a41453d10cc4bfe"
READINESS_SHA256 = "9c89feaf2280731b684f4b3928a3b2abcd438136ac25964e772ea75fc6d4e535"


def jsonable(value):
    if is_dataclass(value):
        return jsonable(asdict(value))
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [jsonable(v) for v in value]
    return value


def immutable_write(path: Path, value) -> None:
    for part in (path, *path.parents):
        if part.is_symlink():
            raise ValueError("Symlink in physical evidence path")
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(
        jsonable(value), sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()
    try:
        with path.open("xb") as stream:
            stream.write(raw)
            stream.flush()
    except FileExistsError:
        if path.is_symlink() or path.read_bytes() != raw:
            raise ValueError("Immutable evidence changed") from None


def actor_tasks(config, data, lock, split):
    """Reopen only the pinned public actor views for the selected stream."""
    if file_digest(Path(lock)) != SPLIT_SHA256:
        raise ValueError("Harvey split lock differs from the pinned task list")
    return {
        tid: load_actor_task(
            data, tid, split=split, split_lock=lock, readiness_digest=READINESS_SHA256
        )
        for tid in config.task_ids
    }


def _results(ctx, channel):
    rows = ctx.views()
    if any(row.failed for row in rows):
        raise RuntimeError(f"Harvey {channel} failed; inspect the original execution event")
    return [row.payload[channel]["diagnostics"] for row in rows]


class _Task(MethodBase):
    async def step(self, ctx):
        rows = _results(ctx, "stage")
        if ctx.step == 1:
            return Commit([Candidate({"head": ctx.put_json(ctx.params["head"])}, name="base")])
        base = rows[0]
        if base["task_finished"]:
            return Abort("Harvey task finished", stop=True)
        head = ctx.put_json(base["head"])
        if ctx.step == 2:
            return Commit(
                [Candidate({"head": head}, name=branch) for branch in ("invariant", "domain")]
            )
        branches = {row["branch"]: row for row in rows[1:]}
        if set(branches) != {"invariant", "domain"} or len(rows) != 3:
            raise ValueError("Harvey aggregation requires both candidate results")
        return Commit([Candidate({"head": head, "pool": ctx.put_json(branches)}, name="aggregate")])

    async def finalize(self, ctx):
        rows = _results(ctx, "stage")
        if not rows or not rows[-1]["task_finished"]:
            raise ValueError("Harvey task has no terminal outcome")
        ctx.outputs.update(
            task_id=ctx.params["task_id"],
            head=rows[-1]["head"],
            answer=next((row["answer"] for row in rows if row.get("answer") is not None), None),
        )


class _Visible:
    async def evaluate(self, cand, ctx):
        return EvaluationRecord(metrics={}, diagnostics=await ctx.execution())


class _Stream(MethodBase):
    async def step(self, ctx):
        rows = _results(ctx, "episode")
        ids = ctx.params["ids"]
        if [row["task_id"] for row in rows] != ids[: ctx.step - 1]:
            raise ValueError("Harvey stream received an unexpected child")
        head = rows[-1]["head"] if rows else ctx.params["head"]
        return Commit([Candidate({"head": ctx.put_json(head)}, name=ids[ctx.step - 1])])

    async def finalize(self, ctx):
        rows = _results(ctx, "episode")
        if [row["task_id"] for row in rows] != ctx.params["ids"]:
            raise ValueError("Harvey stream is missing a child")
        ctx.outputs["tasks"] = rows


class _Episode:
    async def evaluate(self, cand, ctx):
        result = await ctx.children.run(
            "task",
            label=cand.name,
            params={"task_id": cand.name, "head": ctx.read_json(cand.targets["head"])},
        )
        if (
            result["status"] not in ("completed", "stopped")
            or result["outputs"].get("task_id") != cand.name
        ):
            raise ValueError(f"Harvey child failed: {cand.name}")
        return EvaluationRecord(metrics={}, diagnostics=result["outputs"])


class HarveyExperiment:
    def __init__(self, root, config, initial_harness, tasks, execute_stage, *, execution_identity):
        self.root, self.config = Path(root), config
        self.tasks, self.execute_stage = tasks, execute_stage
        self.h0 = validate_harness(initial_harness)
        if digest(self.h0) != config.h0_ref or tuple(tasks) != config.task_ids:
            raise ValueError("Harvey H0 or task order differs from its declaration")
        for tid, task in tasks.items():
            if task.task_id != tid:
                raise ValueError("Harvey actor input differs from its scheduled task")
        self.execution_identity = execution_identity

    async def execute(self, cand, ctx):
        head = ctx.read_json(cand.targets["head"])
        state = State.from_dict(ctx.read_json(Snapshot.from_json(head["state"])))
        plan = next_stage(self.config, state)
        if plan is None or plan.task_id != ctx.params["task_id"]:
            raise ValueError("Harvey stage does not belong to the current child")
        snapshots = dict(head["snapshots"])

        async def dispatch(plan):
            evidence = {
                ref: ctx.read_json(Snapshot.from_json(snapshots[ref]))
                for ref in (*plan.evidence_refs, *plan.library_refs)
            }
            harness = ctx.read_json(Snapshot.from_json(snapshots[plan.harness_ref]))
            physical = await self.execute_stage(
                plan, self.tasks[plan.task_id], harness, evidence, ctx
            )
            envelope = physical["envelope"]
            outcome = validate_feedback(plan, envelope, baseline_files=self.h0)
            record = outcome_record(plan, outcome)
            if record is None:
                raise RuntimeError(f"Unfinished Harvey stage {plan.phase}")
            for ref, payload in envelope["artifacts"].items():
                snapshots[ref] = ctx.put_json(payload).to_json()
            snapshots[record.harness_ref] = ctx.put_json(envelope["files"]).to_json()
            answer = None
            if (self.config.arm == "base" or plan.phase == "final") and record.delivered:
                if not physical.get("answer_files"):
                    raise ValueError("Delivered Harvey answer lacks files")
                answer = ctx.put_tree(physical["answer_files"]).to_json()
            return outcome, record, answer

        if cand.name in ("domain", "invariant"):
            proposal, edit, _ = await dispatch(branch_plan(self.config, state, cand.name))
            probe, _, _ = await dispatch(branch_plan(self.config, state, cand.name, edit))
            refs = {row[k] for row in (proposal, probe) for k in ("outcome_ref", "harness_ref")}
            return {
                "branch": cand.name,
                "proposal": proposal,
                "probe": probe,
                "snapshots": {k: snapshots[k] for k in refs},
            }

        cursor = state.cursor
        if cand.name == "aggregate":
            pool = ctx.read_json(cand.targets["pool"])
            for kind in ("proposal", "probe"):
                for branch in ("invariant", "domain"):
                    row = pool[branch]
                    state = consume(self.config, state, row[kind])
                    snapshots.update(row["snapshots"])
        answer = None
        while state.cursor == cursor:
            outcome, _, artifact = await dispatch(next_stage(self.config, state))
            state = consume(self.config, state, outcome)
            if artifact is not None:
                answer = artifact
            if cand.name == "base":
                break
        return {
            "head": {"state": ctx.put_json(state.to_dict()).to_json(), "snapshots": snapshots},
            "task_finished": state.cursor == cursor + 1,
            "answer": answer,
        }

    async def run(self, *, resume=False, models=None):
        immutable_write(
            self.root / "declaration.json",
            {
                "config": asdict(self.config),
                "recipe": "harvey-ppc-three-commits/v1",
                "execution": self.execution_identity,
                "inputs": {tid: task.input_files for tid, task in self.tasks.items()},
            },
        )
        experiment = Experiment(store_path(self.root), models=models)
        head = {
            "state": experiment.store.put_json(initial_state(self.config).to_dict()).to_json(),
            "snapshots": {self.config.h0_ref: experiment.store.put_json(self.h0).to_json()},
        }
        inner = LayerDefinition(
            name="harvey-task",
            targets={"head": head, "pool": {}},
            method=_Task,
            execute=self,
            x={"stage": _Visible()},
            y={},
            retention=retain_none,
            controls=Controls(max_steps=1 if self.config.arm == "base" else 3),
        )
        outer = LayerDefinition(
            name="harvey-stream",
            targets={"head": head},
            method=_Stream,
            x={"episode": _Episode()},
            y={},
            retention=retain_none,
            controls=Controls(max_steps=len(self.tasks)),
            params={"head": head, "ids": list(self.tasks)},
            inner={
                "task": InnerLayer(
                    inner,
                    NestingPolicy(
                        observe=frozenset({"status", "outputs"}), mutate=frozenset({"params"})
                    ),
                )
            },
        )
        result = await experiment.run(outer, resume=resume)
        if result.status != "completed":
            raise RuntimeError(f"Harvey stream {result.status}: {result.error}")
        rows = result.outputs["tasks"]
        if [r["task_id"] for r in rows] != list(self.tasks):
            raise ValueError("Harvey result order changed")
        state = validate_state(
            self.config,
            State.from_dict(
                experiment.store.read_json(Snapshot.from_json(rows[-1]["head"]["state"]))
            ),
        )
        if state.phase != "done" or state.stopped_reason:
            raise ValueError("Harvey stream did not finish all tasks")
        seal = {
            "tasks": rows,
            "adopted": jsonable(state.adopted),
            "failed_tasks": list(state.failed_tasks),
            "experiences": jsonable(state.experiences),
        }
        immutable_write(self.root / "sealed.json", seal)
        return seal
