"""Harness^2-plus variants P1/P2 with deterministic fakes (no docker, no LLM)."""

from __future__ import annotations

from pathlib import Path

import pytest

from examples.harness2 import splits
from examples.harness2.plus.variants import p1, p2
from examples.harness2.recipe import Config, summary
from recurva import Experiment, Snapshot

from .test_harness2 import hooks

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


class _Child(dict):
    pass


def test_p2_admission_rule():
    out = {"adopted": "r/s3/c0", "labels": {"r/s1/c0": "base1", "r/s3/c0": "agg1"}}
    child = _Child(y={"r/s1/c0": {"val": {"reward": 0.7}}, "r/s3/c0": {"val": {"reward": 0.6}}})
    assert p2.admission(child, out) == {
        "admit": False,
        "reason": "no_gain",
        "y_adopted": 0.6,
        "y_base": 0.7,
    }
    child["y"]["r/s3/c0"]["val"]["reward"] = 0.8
    assert p2.admission(child, out)["admit"]
    assert p2.admission(_Child(y={}), out)["reason"] == "no_y"  # no evidence: upstream rule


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
