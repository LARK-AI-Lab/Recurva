"""Interrupt, crash and resume for recurva."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from recurva import (
    Candidate,
    Commit,
    Controls,
    EvaluationRecord,
    Experiment,
    InnerLayer,
    LayerDefinition,
    MethodBase,
    NestingPolicy,
    primary_metric,
)

CALLS: Counter[str] = Counter()
INTERRUPT_AT: dict[str, object] = {}


class Counting(MethodBase):
    """Stateful Method: remembers every step it took (must survive resume)."""

    def __init__(self) -> None:
        self.history: list[int] = []

    def state(self):
        return {"history": self.history}

    def load_state(self, state):
        self.history = list(state["history"])

    async def step(self, ctx):
        self.history.append(ctx.step)
        value = len(self.history)  # depends on restored state
        return Commit([Candidate({"v": ctx.put_json(value)}, name=f"s{ctx.step}")])


class Score:
    def __init__(self, tag: str) -> None:
        self.tag = tag

    async def evaluate(self, cand, ctx):
        CALLS[f"{self.tag}:{cand.id}"] += 1
        if INTERRUPT_AT.get("candidate") == cand.id and INTERRUPT_AT.get("tag") == self.tag:
            INTERRUPT_AT.clear()
            exp = INTERRUPT_AT_EXP.pop()
            exp.interrupt()
            import asyncio

            await asyncio.sleep(10)  # cancelled by the interrupt
        v = ctx.read_json(cand.targets["v"])
        return EvaluationRecord(metrics={"score": float(v)})


INTERRUPT_AT_EXP: list[Experiment] = []


def single(steps: int = 5) -> LayerDefinition:
    return LayerDefinition(
        name="single",
        targets={"v": 0},
        method=Counting,
        x={"x": Score("x")},
        y={"y": Score("y")},
        objective_y=primary_metric("score"),
        controls=Controls(max_steps=steps),
    )


def arm(exp: Experiment, candidate: str, tag: str = "x") -> None:
    INTERRUPT_AT.update(candidate=candidate, tag=tag)
    INTERRUPT_AT_EXP[:] = [exp]


async def test_interrupt_then_resume_single_layer(tmp_path: Path):
    CALLS.clear()
    reference = await Experiment(tmp_path / "ref").run(single())
    CALLS.clear()

    exp = Experiment(tmp_path / "exp")
    hooks: list[str] = []
    exp.on_shutdown(lambda: hooks.append("cleanup"))
    arm(exp, "single-1/s3/c0")
    first = await exp.run(single())
    assert first.status == "cancelled" and hooks == ["cleanup"]
    events = list(exp.store.events())
    fin = [e for e in events if e["type"] == "run.finished"]
    assert fin and fin[-1]["interrupted"] is True
    done_before = dict(CALLS)

    resumed = await Experiment(tmp_path / "exp").run(single(), resume=True)
    assert resumed.status == "completed" and resumed.steps == 5
    # finished evaluations were not repeated; the interrupted one was
    for key in ("x:single-1/s1/c0", "y:single-1/s1/c0", "x:single-1/s2/c0", "y:single-1/s2/c0"):
        assert CALLS[key] == done_before[key] == 1
    assert CALLS["x:single-1/s3/c0"] == 2
    # Method state was restored, so values continue 1..5 exactly as the reference
    assert resumed.objective_y == reference.objective_y
    assert resumed.retained == reference.retained


async def test_resume_finished_experiment_returns_result(tmp_path: Path):
    await Experiment(tmp_path).run(single(2))
    again = await Experiment(tmp_path).run(single(2), resume=True)
    assert again.status == "completed" and len(again.candidates) == 2


async def test_non_empty_dir_requires_resume(tmp_path: Path):
    await Experiment(tmp_path).run(single(1))
    with pytest.raises(ValueError, match="resume=True"):
        await Experiment(tmp_path).run(single(1))


# ---------------------------------------------------------------------------
# Nested: finished children are reused, the interrupted child is resumed


class Outer(MethodBase):
    async def step(self, ctx):
        return Commit([Candidate({"k": ctx.put_json(ctx.step)}, name=f"o{ctx.step}")])


class Episode:
    async def evaluate(self, cand, ctx):
        k = ctx.read_json(cand.targets["k"])
        best = float("-inf")
        for part in ("a", "b"):  # two sequential children per evaluation
            child = await ctx.children.run("inner", params={"k": k}, label=f"{part}{k}")
            best = max(best, max(v for v in child["objective_y"].values() if v is not None))
        CALLS[f"episode:{cand.id}"] += 1
        return EvaluationRecord(metrics={"best": best})


class Inner(MethodBase):
    async def step(self, ctx):
        return Commit([Candidate({"v": ctx.put_json(ctx.params["k"] * 10 + ctx.step)})])


def nested() -> LayerDefinition:
    inner = LayerDefinition(
        name="inner",
        targets={"v": 0},
        method=Inner,
        x={"x": Score("ix")},
        y={"y": Score("iy")},
        objective_y=primary_metric("score"),
        controls=Controls(max_steps=3),
    )
    return LayerDefinition(
        name="outer",
        targets={"k": 0},
        method=Outer,
        x={"episode": Episode()},
        objective_x=primary_metric("best"),
        controls=Controls(max_steps=3),
        inner={"inner": InnerLayer(inner, NestingPolicy(observe=frozenset({"status", "y"})))},
    )


async def test_interrupt_inside_child_then_resume(tmp_path: Path):
    CALLS.clear()
    reference = await Experiment(tmp_path / "ref").run(nested())
    CALLS.clear()

    exp = Experiment(tmp_path / "exp")
    # outer candidate 2 runs inner-4 (a) then inner-5 (b); interrupt inside inner-5
    arm(exp, "inner-5/s2/c0", tag="ix")
    first = await exp.run(nested())
    assert first.status == "cancelled"
    ix_before = {k: v for k, v in CALLS.items() if k.startswith(("ix:", "iy:"))}

    exp2 = Experiment(tmp_path / "exp")
    resumed = await exp2.run(nested(), resume=True)
    assert resumed.status == "completed"
    assert resumed.objective_x == reference.objective_x
    events = list(exp2.store.events())
    charges = Counter()
    for event in events:
        if event["type"] == "usage":
            charges.update(event["amounts"])
    assert resumed.cost == dict(charges)
    reused = [e["child"] for e in events if e["type"] == "child.reused"]
    resumed_runs = [e["run"] for e in events if e["type"] == "run.resumed"]
    # outer candidate 1 was fully evaluated: its children are not touched at all;
    # candidate 2's evaluation re-runs: inner-4 (finished) is reused, inner-5 resumed
    assert reused == ["inner-4"]
    assert "inner-5" in resumed_runs
    assert all(
        ix_before[k] == CALLS[k] == 1 for k in ix_before if k.split(":")[1].startswith("inner-4/")
    )
    # after the resume point, neither child was started afresh
    resume_seq = next(e["seq"] for e in events if e["type"] == "experiment.resumed")
    restarted = [e["run"] for e in events if e["seq"] > resume_seq and e["type"] == "run.started"]
    assert "inner-4" not in restarted and "inner-5" not in restarted


async def test_resume_after_crash_without_terminal_events(tmp_path: Path):
    CALLS.clear()
    reference = await Experiment(tmp_path / "ref").run(single())
    exp_dir = tmp_path / "crash"
    await Experiment(exp_dir).run(single())
    # simulate a hard kill after step 3 committed: drop every later event
    lines = (exp_dir / "events.jsonl").read_text().splitlines()
    import json

    cut = next(
        i
        for i, ln in enumerate(lines)
        if json.loads(ln)["type"] == "step.committed" and json.loads(ln)["step"] == 3
    )
    (exp_dir / "events.jsonl").write_text("\n".join(lines[: cut + 1]) + "\n")
    resumed = await Experiment(exp_dir).run(single(), resume=True)
    assert resumed.status == "completed" and resumed.steps == 5
    assert resumed.objective_y == reference.objective_y


async def test_same_experiment_requires_resume(tmp_path):
    exp = Experiment(tmp_path)
    result = await exp.run(single(1))
    with pytest.raises(ValueError, match="resume=True"):
        await exp.run(single(1))
    assert await exp.run(single(1), resume=True) == result


async def test_last_committed_outputs_survive_interrupt(tmp_path):
    from dataclasses import replace

    class WithOutput(Counting):
        async def step(self, ctx):
            ctx.outputs["snapshot"] = ctx.put_json(ctx.step)
            return await super().step(ctx)

    definition = replace(single(1), method=WithOutput)
    exp = Experiment(tmp_path)
    arm(exp, "single-1/s1/c0")
    assert (await exp.run(definition)).status == "cancelled"
    resumed = await Experiment(tmp_path).run(definition, resume=True)
    assert exp.store.read_json(resumed.outputs["snapshot"]) == 1


async def test_crash_mid_commit_then_resume_twice(tmp_path):
    import json

    await Experiment(tmp_path).run(single(2))
    path = tmp_path / "events.jsonl"
    lines = path.read_bytes().splitlines(keepends=True)
    cut = next(i for i, line in enumerate(lines) if json.loads(line)["type"] == "commit")
    path.write_bytes(b"".join(lines[: cut + 1]))
    for _ in range(2):
        result = await Experiment(tmp_path).run(single(2), resume=True)
        assert [c.step for c in result.candidates] == [1, 2]


@pytest.mark.parametrize("tail", [b'{"seq":', b'{"text":"\xe4', b'{"seq":2,"type":"ok"}'])
def test_repair_partial_tail_only_on_append(tmp_path, tail):
    from recurva import Store

    path = tmp_path / "events.jsonl"
    original = b'{"seq":1,"type":"ok"}\n' + tail
    path.write_bytes(original)
    store = Store(tmp_path)
    count = 2 if tail.endswith(b"}") else 1
    assert len(list(store.events())) == count
    assert path.read_bytes() == original
    store.emit("next")
    assert [e["seq"] for e in Store(tmp_path).events()] == list(range(1, count + 2))


def test_corrupt_interior_event_is_fatal(tmp_path):
    import json

    from recurva import Store

    (tmp_path / "events.jsonl").write_bytes(b'bad\n{"seq":2,"type":"ok"}\n')
    with pytest.raises(json.JSONDecodeError):
        list(Store(tmp_path).events())


async def test_preopened_experiment_refreshes_log_and_sequence(tmp_path):
    before = Experiment(tmp_path)
    await Experiment(tmp_path).run(single(1))
    with pytest.raises(ValueError, match="resume=True"):
        await before.run(single(1))
    await before.run(single(1), resume=True)
    seq = [event["seq"] for event in before.store.events()]
    assert seq == list(range(1, len(seq) + 1))


async def test_resumed_budget_includes_completed_descendants(tmp_path):
    from dataclasses import replace

    from recurva import Budget, Limit

    exp = Experiment(tmp_path)
    arm(exp, "inner-5/s2/c0", tag="ix")
    definition = replace(nested(), budget=Budget({"evaluations": Limit(30)}))
    assert (await exp.run(definition)).status == "cancelled"
    resumed = await exp.run(definition, resume=True)
    assert resumed.status == "budget_exhausted"
    count = sum(
        e["amounts"].get("evaluations", 0) for e in exp.store.events() if e["type"] == "usage"
    )
    assert resumed.cost["evaluations"] == count > 30


async def test_resume_before_first_commit_does_not_check_empty_feedback(tmp_path):
    import asyncio

    exp = Experiment(tmp_path)
    first = True

    class Interrupted(MethodBase):
        async def step(self, ctx):
            nonlocal first
            if first:
                first = False
                exp.interrupt()
                await asyncio.sleep(0)
            return Commit([Candidate({})])

    class Grade:
        async def evaluate(self, cand, ctx):
            return EvaluationRecord(metrics={"ok": 1})

    definition = LayerDefinition(
        "first",
        {},
        Interrupted,
        x={"x": Grade()},
        controls=Controls(stop_when=lambda views: all(v.failed for v in views)),
    )
    assert (await exp.run(definition)).status == "cancelled"
    result = await exp.run(definition, resume=True)
    assert result.status == "completed" and len(result.candidates) == 1


async def test_observation_fields_cannot_overwrite_event_metadata(tmp_path):
    class Log(MethodBase):
        async def step(self, ctx):
            ctx.heartbeat(seq="epoch-2", t="yesterday", layer="progress", sealed=True)
            ctx.log("hello", type="run.finished")
            ctx.metric("score", 1, seq=-1)
            return Commit([])

    definition = LayerDefinition("log", {}, Log)
    exp = Experiment(tmp_path)
    result = await exp.run(definition)
    assert result.status == "completed"
    events = list(exp.store.events())
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert all(isinstance(e["t"], float) for e in events)
    assert [e["message"] for e in events if e["type"] == "log"] == ["hello"]
    heartbeat = next(e for e in events if e["type"] == "heartbeat")
    assert heartbeat["layer"] == "log" and not heartbeat["sealed"]
    assert heartbeat["user_fields"]["seq"] == "epoch-2"
    assert await exp.run(definition, resume=True) == result
