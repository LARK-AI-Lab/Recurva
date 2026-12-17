"""Regression tests for settlement, cancellation and hierarchical budgets."""

import asyncio
from dataclasses import replace

import pytest

from recurva import (
    Budget,
    Candidate,
    Commit,
    Controls,
    EvaluationRecord,
    Experiment,
    InnerLayer,
    LayerDefinition,
    Limit,
    MethodBase,
    NestingPolicy,
    primary_metric,
)
from recurva.budget import Account


class Propose(MethodBase):
    async def step(self, ctx):
        return Commit([Candidate({})])


class Score:
    async def evaluate(self, candidate, ctx):
        return EvaluationRecord(metrics={"value": 1})


class Broken:
    async def evaluate(self, candidate, ctx):
        raise ValueError("suite failed")


def layer(**options):
    return LayerDefinition("test", {}, method=Propose, **options)


async def test_missing_primary_suite_is_unscored(tmp_path):
    suites = {"broken": Broken(), "working": Score()}
    score = primary_metric("value", "broken")
    exp = Experiment(tmp_path)
    result = await exp.run(layer(x=suites, y=suites, objective_x=score, objective_y=score))
    assert result.status == "completed"
    assert result.objective_x == result.objective_y == {result.candidates[0].id: None}
    assert not result.retained
    assert sum(e["type"] == "eval.failed" for e in exp.store.events()) == 2


@pytest.mark.parametrize("hook", ["objective_y", "retention"])
async def test_failed_settlement_is_terminal(tmp_path, hook):
    def broken(*args):
        raise RuntimeError("bad callback")

    options = {"objective_y": primary_metric("value"), hook: broken}
    exp = Experiment(tmp_path)
    result = await exp.run(layer(y={"score": Score()}, **options))
    assert result.status == "failed" and "bad callback" in result.error
    assert [e["type"] for e in exp.store.events()][-2:] == ["run.finished", "experiment.finished"]


async def test_simultaneous_hard_limits(tmp_path):
    class Parent(MethodBase):
        async def step(self, ctx):
            await ctx.children.run("inner")
            return Commit([])

    budget = Budget({"evaluations": Limit(0)})
    child = layer(x={"test": Score()}, budget=budget)
    exp = Experiment(tmp_path)
    result = await exp.run(
        LayerDefinition("outer", {}, Parent, budget=budget, inner={"inner": InnerLayer(child)})
    )
    assert result.status == "budget_exhausted" and "outer" in result.error
    assert result.cost["evaluations"] == 1
    events = list(exp.store.events())
    for kind in ("budget.exhausted", "run.finished"):
        assert sorted(e["run"] for e in events if e["type"] == kind) == ["outer-1", "test-2"]


async def test_wall_limit_cancels_unmetered_work(tmp_path):
    finished = False

    class Slow(MethodBase):
        async def step(self, ctx):
            nonlocal finished
            await asyncio.sleep(0.2)
            finished = True
            return Commit([])

    result = await Experiment(tmp_path).run(
        LayerDefinition("slow", {}, Slow, budget=Budget({"wall_seconds": Limit(0.02)}))
    )
    assert not finished
    assert result.status == "budget_exhausted" and "wall_seconds" in result.error


def test_remaining_includes_parent_elapsed_time():
    parent = Account("root", None, {"wall_seconds": Limit(100)}, lambda *_: None)
    parent.started -= 80
    assert parent.child("new", {}).remaining()["wall_seconds"] == pytest.approx(20, abs=1)


def test_reject_invalid_configuration():
    child = layer()
    for policy in [NestingPolicy(observe=frozenset({"Y"})), NestingPolicy(mutate=frozenset({"x"}))]:
        with pytest.raises(ValueError):
            layer(inner={"child": InnerLayer(child, policy)}).validate()
    for definition in (
        replace(child, name="../bad"),
        layer(controls=Controls(eval_concurrency=0)),
        layer(budget=Budget({"steps": Limit(1, "warn")})),
        layer(budget=Budget({"steps": Limit(-1)})),
    ):
        with pytest.raises(ValueError):
            definition.validate()
    nested = {}
    cyclic = layer(inner=nested)
    nested["self"] = InnerLayer(cyclic)
    with pytest.raises(ValueError, match="cycl"):
        cyclic.validate()


async def test_committed_targets_read_only(tmp_path):
    result = await Experiment(tmp_path).run(layer())
    with pytest.raises(TypeError):
        result.candidates[0].targets["new"] = None


async def test_cancelling_feedback_waiter_preserves_shared_evaluation(tmp_path):
    release = asyncio.Event()

    class SlowScore(Score):
        async def evaluate(self, candidate, ctx):
            await release.wait()
            return await super().evaluate(candidate, ctx)

    class Waiter(Propose):
        async def step(self, ctx):
            if ctx.step == 1:
                return await super().step(ctx)
            ids = ["test-1/s1/c0"]
            waiter = asyncio.create_task(ctx.feedback.wait(ids))
            await asyncio.sleep(0)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            release.set()
            assert len(await ctx.feedback.wait(ids)) == 1
            return Commit([])

    result = await Experiment(tmp_path).run(
        LayerDefinition(
            "test",
            {},
            Waiter,
            x={"score": SlowScore()},
            controls=Controls(max_steps=2, await_x=False),
        )
    )
    assert result.status == "completed" and len(result.x) == 1


@pytest.mark.parametrize(
    ("placement", "expected_status", "started"),
    [("parent", "budget_exhausted", 1), ("edge", "completed", 2)],
)
async def test_child_run_limits_count_attempts(tmp_path, placement, expected_status, started):
    class Parent(MethodBase):
        async def step(self, ctx):
            for label in ("one", "two"):
                await ctx.children.run("task", label=label)
            return Commit([])

    limit = Budget({"child_runs": Limit(1)})
    edge = NestingPolicy(budget=limit if placement == "edge" else None)
    root = LayerDefinition(
        "root",
        {},
        Parent,
        inner={"task": InnerLayer(layer(), edge)},
        budget=limit if placement == "parent" else Budget(),
    )
    exp = Experiment(tmp_path)
    result = await exp.run(root)
    assert result.status == expected_status
    assert result.cost["child_runs"] == 2
    assert (
        sum(e["type"] == "run.started" and e["parent"] == result.run_id for e in exp.store.events())
        == started
    )
