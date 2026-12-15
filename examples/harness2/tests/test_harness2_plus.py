"""Harness^2-plus variants P1/P2 with deterministic fakes (no docker, no LLM)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from examples.harness2 import splits
from examples.harness2.plus.variants import p1, p2
from examples.harness2.recipe import Config, summary
from recurva import Experiment, Snapshot

from .test_harness2 import fake_execute, hooks

VAL = ["v1", "v2"]


@pytest.fixture(autouse=True)
def fake_splits(monkeypatch):
    monkeypatch.setattr(
        splits, "load", lambda: {"by_category": {"data-file-ops": {"val": VAL, "stream": []}}}
    )


async def test_p1_inner_y_is_measured_on_val_tasks(tmp_path: Path):
    cfg = Config(out=tmp_path, k=1, hooks=hooks())
    exp = Experiment(tmp_path / "exp")
    result = await exp.run(p1.make_definitions(cfg, ["t1", "t2"]))
    assert result.status == "completed"
    events = list(exp.store.events())
    y = [e for e in events if e["type"] == "eval.finished" and e["role"] == "y"]
    suites = {e["suite"] for e in y}
    assert suites == {"workbuddy", "val"}  # same-task Y kept, held-out Y added
    val = [e for e in y if e["suite"] == "val"]
    assert all(e["sealed"] for e in val)
    assert all(e["record"]["metrics"]["tasks"] == len(VAL) for e in val)
    # every candidate was rolled out on every val task, under rollouts_val/
    assert len(list((tmp_path / "rollouts_val").rglob("result.txt"))) == len(val) * len(VAL)
    # Y-side model usage is sealed
    vis = {e["source"] for e in events if e["type"] == "usage" and not e["sealed"]}
    assert not vis & {"executor_val", "judge_val"}
    s = summary(result, events)
    assert set(s["t1"]["val_rewards"]) == {"base1", "inv1", "dom1", "agg1"}
    assert s["t1"]["adopted"] == "agg1"  # adoption unchanged: still blind


async def test_p2_admits_lessons_only_on_val_gain(tmp_path: Path):
    cfg = Config(out=tmp_path, k=1, hooks=hooks())
    exp = Experiment(tmp_path / "exp")
    result = await exp.run(p2.make_definitions(cfg, ["t1", "t2"]))
    assert result.status == "completed"
    events = list(exp.store.events())
    ep = [
        e
        for e in events
        if e["type"] == "eval.finished" and e["role"] == "x" and e["suite"] == "episode"
    ]
    gate = ep[0]["record"]["diagnostics"]["gate"]
    # in the fake, agg (more guidance) scores higher than base on val: admitted
    assert gate["admit"] and gate["y_adopted"] > gate["y_base"]
    t2 = next(e for e in events if e["type"] == "run.started" and e.get("label") == "t2")
    lib = exp.store.read_tree_text(Snapshot.from_json(t2["targets"]["library"]))
    assert "harnesses/t1/harness/guardrails.md" in lib


def test_p2_admission_rule():
    out = {"adopted": "r/s3/c0", "labels": {"r/s1/c0": "base1", "r/s3/c0": "agg1"}}
    complete = {"tasks": 2, "graded": 2}
    child = {
        "y": {
            "r/s1/c0": {"val": {**complete, "reward": 0.7}},
            "r/s3/c0": {"val": {**complete, "reward": 0.6}},
        }
    }
    assert p2.admission(child, out) == {
        "admit": False,
        "reason": "no_gain",
        "y_adopted": 0.6,
        "y_base": 0.7,
    }
    child["y"]["r/s3/c0"]["val"]["reward"] = 0.8
    assert p2.admission(child, out)["admit"]
    child["y"]["r/s3/c0"]["val"]["graded"] = 1
    assert not p2.admission(child, out)["admit"]
    without_scores = p2.admission({"y": {}}, out)
    assert not without_scores["admit"] and without_scores["reason"] == "no_y"


def test_p2_requires_a_gain_over_every_complete_baseline():
    out = {"adopted": "a", "labels": {"b1": "base1", "b2": "base2", "a": "agg1"}}
    child = {
        "y": {
            cid: {"val": {"reward": value, "tasks": 2, "graded": 2}}
            for cid, value in (("b1", 0.1), ("b2", 0.9), ("a", 0.4))
        }
    }
    gate = p2.admission(child, out)
    assert not gate["admit"] and gate["y_base"] == 0.9
    child["y"]["a"]["val"]["reward"] = 1.0
    assert p2.admission(child, out)["admit"]
    child["y"]["b2"]["val"]["graded"] = 1
    assert p2.admission(child, out)["reason"] == "incomplete"
    del child["y"]["b2"]
    assert p2.admission(child, out)["reason"] == "no_y"


def test_resume_reuses_config_across_event_loops(tmp_path):
    first = Experiment(tmp_path / "exp")
    h = hooks()

    def interrupt_once(task, tree, **kw):
        ro = fake_execute(task, tree, **kw)
        if task.task_id == "t1" and kw["label"] == "agg1" and not first.interrupted:
            first.interrupt()
        return ro

    h.execute = interrupt_once
    cfg = Config(tmp_path, docker_slots=1, hooks=h)
    tasks = ["t1", "t2"]
    assert asyncio.run(first.run(p1.make_definitions(cfg, tasks))).status == "cancelled"
    resumed = Experiment(tmp_path / "exp")
    result = asyncio.run(resumed.run(p1.make_definitions(cfg, tasks), resume=True))
    events = list(resumed.store.events())
    assert result.status == "completed"
    assert not [e for e in events if e["type"] in {"execution.failed", "eval.failed"}]
    rows = summary(result, events)
    assert [rows[t]["status"] for t in tasks] == ["completed", "completed"]


async def test_validation_error_preserves_successful_cases(tmp_path):
    h = hooks()

    def execute(task, tree, **kw):
        if task.task_id == "v2":
            raise RuntimeError("sandbox unavailable")
        return fake_execute(task, tree, **kw)

    h.execute = execute
    exp = Experiment(tmp_path / "exp")
    result = await exp.run(p2.make_definitions(Config(tmp_path, hooks=h), ["t1"]))
    gate = next(iter(result.x.values()))["episode"].diagnostics["gate"]
    assert not gate["admit"] and gate["reason"] == "incomplete"
    records = [
        e["record"]
        for e in exp.store.events()
        if e["type"] == "eval.finished" and e["suite"] == "val"
    ]
    assert len(records) == 4
    for record in records:
        assert record["metrics"] == {"tasks": 2, "graded": 1}
        good, bad = record["cases"]
        assert good["reward"] is not None
        assert bad["reward"] is None and bad["error"] == "RuntimeError"


async def test_validation_and_stream_rollouts_share_the_docker_limit(tmp_path):
    import threading
    import time

    h = hooks()
    lock = threading.Lock()
    active = peak = 0

    def tracked(task, tree, **kw):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            time.sleep(0.005)
            return fake_execute(task, tree, **kw)
        finally:
            with lock:
                active -= 1

    h.execute = tracked
    cfg = Config(tmp_path, docker_slots=1, hooks=h)
    result = await Experiment(tmp_path / "exp").run(p1.make_definitions(cfg, ["t1"]))
    assert result.status == "completed" and peak == 1


async def test_incomplete_validation_cannot_create_a_gain(tmp_path):
    h = hooks()

    def execute(task, tree, **kw):
        ro = fake_execute(task, tree, **kw)
        if "@" in kw["label"]:
            scores = [0.9, 0.5] if kw["label"].startswith("base") else [0.8, None]
            ro.grade.reward = scores[VAL.index(task.task_id)]
        return ro

    h.execute = execute
    exp = Experiment(tmp_path / "exp")
    result = await exp.run(p2.make_definitions(Config(tmp_path, hooks=h), ["t1"]))
    gate = next(iter(result.x.values()))["episode"].diagnostics["gate"]
    assert not gate["admit"] and gate["reason"] == "incomplete"
    assert gate["y_adopted"] is None and gate["y_base"] == 0.7
    assert "cue t1" not in exp.store.read_tree_text(result.outputs["library"])["INDEX.md"]


@pytest.mark.parametrize("variant", ["P1", "P2"])
def test_variant_launcher_forwards_category_to_the_same_module(monkeypatch, variant):
    import sys

    from examples.harness2.plus import run

    args = ["--category", "all", "--out", "runs/test"]
    monkeypatch.setattr(sys, "argv", ["run", "--variant", variant, *args])
    calls = []
    monkeypatch.setattr(
        run.base_run, "main", lambda factory, **kwargs: calls.append((factory, kwargs))
    )
    run.main()
    assert calls == [
        (
            run.VARIANTS[variant],
            {"launcher": ("-m", "examples.harness2.plus.run", "--variant", variant), "argv": args},
        )
    ]
