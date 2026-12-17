import asyncio
import json
from collections import Counter
from dataclasses import asdict

import pytest

from examples.harvey import run_with_key, team_experiment
from examples.harvey.online.data import ActorTask
from examples.harvey.online.planner import StreamConfig, digest
from examples.harvey.online.protocol import parse_experience
from examples.harvey.team_experiment import HarveyExperiment
from recurva import Experiment


@pytest.mark.asyncio
async def test_key_runner_rejects_source_change_before_redispatch(tmp_path, monkeypatch):
    ids = ("finance/first",)
    h0 = {"system_prompt.md": "inspect source"}
    cfg = StreamConfig("base", ids, digest("data"), digest(h0), digest("source"), digest(ids))
    task = ActorTask(ids[0], "fixture", ids[0], "Read the file", ("out.txt",), tmp_path, ())
    spec = tmp_path / "spec.json"
    backend = {
        "credentials": {"base_url_env": "TEST_BASE", "api_key_env": "TEST_KEY"},
        "limits": {"max_request_bytes": 10000, "request_timeout_seconds": 10},
        "solver_model": "solver",
        "improver_model": "improver",
    }
    spec.write_text(json.dumps({"stream": asdict(cfg), "h0": h0, "backend": backend}))
    monkeypatch.setenv("TEST_BASE", "https://fixture.invalid")
    monkeypatch.setenv("TEST_KEY", "fixture")
    monkeypatch.setattr(run_with_key, "actor_tasks", lambda *args: {task.task_id: task})
    monkeypatch.setattr(run_with_key, "LabExecutor", lambda *args, **kwargs: None)
    source = {"worker.py": "v1"}
    monkeypatch.setattr(run_with_key, "source_hashes", lambda _: source)

    def stop_before_dispatch(*args, **kwargs):
        raise RuntimeError("dispatch boundary")

    monkeypatch.setattr(team_experiment, "Experiment", stop_before_dispatch)
    root = tmp_path / "run"
    with pytest.raises(RuntimeError, match="dispatch boundary"):
        await run_with_key.run(tmp_path, spec, root, context_profile="legacy")
    source["worker.py"] = "v2"
    with pytest.raises(ValueError, match="Immutable evidence changed"):
        await run_with_key.run(tmp_path, spec, root, resume=True, context_profile="legacy")
    assert not (root / "transport-resumes.jsonl").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fail_final", "interrupt"), [(False, False), (False, True), (True, False)]
)
async def test_harvey_finishes_and_reopens_without_redispatch(
    tmp_path, monkeypatch, fail_final, interrupt
):
    ids = ("finance/first", "finance/second")
    if interrupt or fail_final:
        ids += ("contracts/third",)
    h0 = {"system_prompt.md": "inspect source"}
    cfg = StreamConfig("h2-rear-k1", ids, digest("data"), digest(h0), digest("source"), digest(ids))
    tasks = {
        tid: ActorTask(tid, "fixture", tid, "Read the file", ("out.txt",), tmp_path, ())
        for tid in ids
    }
    calls, reads = [], []

    barriers = {(tid, pair): asyncio.Barrier(2) for tid in ids for pair in ("propose", "probe")}
    schedulers = []

    def capture(*args, **kwargs):
        scheduler = Experiment(*args, **kwargs)
        schedulers.append(scheduler)
        return scheduler

    monkeypatch.setattr(team_experiment, "Experiment", capture)

    async def execute(plan, task, harness, evidence, ctx):
        phase = plan.phase
        if interrupt and task.task_id == ids[0] and phase == "compose" and len(schedulers) == 1:
            schedulers[0].interrupt()
            await asyncio.Event().wait()
        calls.append((task.task_id, phase))
        pair, _, branch = phase.partition("_")
        if pair in ("propose", "probe"):
            await asyncio.wait_for(barriers[task.task_id, pair].wait(), timeout=2)
            if pair == "propose":
                assert harness == h0
                assert list(plan.evidence_refs) == [
                    ref for ref in evidence if evidence[ref]["phase"] == "reference"
                ]
                harness = {**harness, "system_prompt.md": branch}
            else:
                assert harness["system_prompt.md"] == branch
        if phase == "compose":
            assert [evidence[ref]["phase"] for ref in plan.evidence_refs] == [
                "reference",
                "propose_invariant",
                "propose_domain",
                "probe_invariant",
                "probe_domain",
            ]
        for ref in plan.library_refs:
            assert evidence[ref]["experience"]["lesson"] == "Compare document dates"
            reads.append((task.task_id, phase, evidence[ref]["task_id"]))
        delivered = not (fail_final and task.task_id == ids[0] and phase == "final")
        payload = {"task_id": task.task_id, "phase": phase, "harness": harness}
        if phase == "reflect":
            text = (
                "<experience>cue: date\n"
                "lesson: Compare document dates\n"
                "evidence: File A</experience>"
            )
            payload.update(
                execution={"status": "ok"}, reflection=text, experience=parse_experience(text)
            )
        ref = digest(payload)
        outcome = {
            "task_id": task.task_id,
            "phase": phase,
            "operation_key": plan.operation_key,
            "status": "ok",
            "delivered": delivered,
            "harness_ref": digest(harness),
            "outcome_ref": ref,
        }
        return {
            "answer_files": {"out.txt": task.task_id.encode()} if delivered else {},
            "envelope": {
                "plan": json.loads(json.dumps(asdict(plan))),
                "outcome": outcome,
                "artifacts": {ref: payload},
                "files": harness,
            },
        }

    def experiment(fn):
        return HarveyExperiment(tmp_path, cfg, h0, tasks, fn, execution_identity="fixture-v1")

    if interrupt:
        with pytest.raises(RuntimeError, match="cancelled"):
            await asyncio.wait_for(experiment(execute).run(), timeout=4)
        assert len(calls) == 5
    seal = await experiment(execute).run(resume=interrupt)
    events = [
        json.loads(line) for line in (tmp_path / "recurva/events.jsonl").read_text().splitlines()
    ]
    commits = [
        len(e["candidates"])
        for e in events
        if e["type"] == "step.committed" and e["layer"] == "harvey-task"
    ]
    assert commits == [1, 2, 1] * len(ids)
    phases = (
        "reference",
        "propose_invariant",
        "propose_domain",
        "probe_invariant",
        "probe_domain",
        "compose",
        "final",
        "reflect",
    )
    assert Counter(calls) == Counter(
        (tid, phase)
        for tid in ids
        for phase in phases
        if not (fail_final and tid == ids[0] and phase == "reflect")
    )
    assert [v["task_id"] for v in seal["experiences"]] == list(ids[int(fail_final) :])
    assert seal["failed_tasks"] == list(ids[: int(fail_final)])
    assert sorted(reads) == sorted(
        []
        if fail_final
        else [(ids[1], p, ids[0]) for p in ("propose_invariant", "propose_domain", "compose")]
    )
    assert (
        await experiment(lambda *args: pytest.fail("repeated execution")).run(resume=True) == seal
    )
