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
    Scored,
    primary_metric,
    retain_best,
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


@pytest.mark.parametrize("charge", [2, 20])
async def test_failed_child_gather_waits_for_sibling_cleanup(tmp_path, charge):
    started = asyncio.Event()
    cleaned = asyncio.Event()

    class Slow(MethodBase):
        async def step(self, ctx):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                cleaned.set()
                ctx.usage({"cost_usd": charge})

    class Episode:
        async def evaluate(self, candidate, ctx):
            async def bad_call():
                await started.wait()
                return await ctx.children.run("unknown")

            await ctx.children.gather(ctx.children.run("slow"), bad_call())

    root = layer(
        x={"episode": Episode()},
        budget=Budget({"cost_usd": Limit(5)}),
        inner={"slow": InnerLayer(LayerDefinition("slow", {}, Slow))},
    )
    exp = Experiment(tmp_path)
    result = await asyncio.wait_for(exp.run(root), 3)
    assert cleaned.is_set()
    assert result.cost["cost_usd"] == charge
    events = list(exp.store.events())
    finished = [e["status"] for e in events if e["type"] == "run.finished"]
    if charge > 5:
        assert result.status == "budget_exhausted"
        assert finished == ["budget_exhausted", "budget_exhausted"]
    else:
        assert finished == ["cancelled", "completed"]
        assert any(e["type"] == "eval.failed" and "unknown" in e["error"] for e in events)
    assert events[-1]["type"] == "experiment.finished"
    assert await exp.run(root, resume=True) == result


async def test_abandoned_shared_execution_stops_before_settlement(tmp_path):
    started, cleaned = asyncio.Event(), asyncio.Event()

    class Rollout:
        async def execute(self, cand, ctx):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()

    class TimedOut:
        async def evaluate(self, cand, ctx):
            waiter = asyncio.create_task(ctx.execution())
            await started.wait()
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            raise TimeoutError("stopped waiting")

    exp = Experiment(tmp_path)
    await asyncio.wait_for(exp.run(layer(x={"x": TimedOut()}, execute=Rollout())), 3)
    assert cleaned.is_set()


@pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("source", ["metric", "objective"])
async def test_nonfinite_scores_never_win_or_enter_the_log(tmp_path, number, source):
    import json

    class Two(MethodBase):
        async def step(self, ctx):
            return Commit([Candidate({}), Candidate({})])

    class Grade:
        async def evaluate(self, cand, ctx):
            value = number if source == "metric" and not cand.index else float(cand.index)
            return EvaluationRecord(metrics={"value": value})

    def objective(records):
        score = records["grade"].metrics["value"]
        return number if source == "objective" and not score else score

    exp = Experiment(tmp_path)
    definition = LayerDefinition("test", {}, Two, y={"grade": Grade()}, objective_y=objective)
    result = await exp.run(definition)
    assert result.status == "completed"
    assert result.objective_y == {"test-1/s1/c0": None, "test-1/s1/c1": 1.0}
    assert result.retained == ["test-1/s1/c1"]
    first, second = result.candidates
    assert retain_best([Scored(first, number), Scored(second, 1.0)], None) == [second.id]
    assert await exp.run(definition, resume=True) == result
    json.dumps(list(exp.store.events()), allow_nan=False)


@pytest.mark.parametrize("role", ["x", "y"])
def test_multi_suite_objective_requires_an_explicit_suite(role):
    suites = {"first": Score(), "second": Broken()}
    definition = layer(**{role: suites, f"objective_{role}": primary_metric("value")})
    with pytest.raises(ValueError, match="suite"):
        definition.validate()
    records = {s: EvaluationRecord(metrics={"value": i}) for i, s in enumerate(suites)}
    with pytest.raises(ValueError, match="suite"):
        primary_metric("value")(records)
    assert primary_metric("value", suite="first")(records) == 0


@pytest.mark.parametrize("invalid", ["unknown", "raw"])
async def test_invalid_batch_does_not_publish_a_partial_commit(tmp_path, invalid):
    class BadBatch(MethodBase):
        async def step(self, ctx):
            targets = {"unknown": ctx.put_json(3)} if invalid == "unknown" else {"raw": 3}
            return Commit([Candidate({}), Candidate(targets)])

    definition = LayerDefinition("test", {"raw": 1}, BadBatch, x={"x": Score()})
    exp = Experiment(tmp_path)
    result = await exp.run(definition)
    assert result.status == "failed" and invalid in result.error
    assert not result.candidates and not result.objective_x
    assert await exp.run(definition, resume=True) == result
    assert not {"commit", "eval.started", "step.committed"} & {
        e["type"] for e in exp.store.events()
    }


async def test_cleanup_charge_does_not_interrupt_parent_settlement(tmp_path):
    started = asyncio.Event()

    class Slow(MethodBase):
        async def step(self, ctx):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                ctx.usage({"cost_usd": 20})

    class Episode:
        async def evaluate(self, candidate, ctx):
            await ctx.children.run("slow")

    class Parent(Propose):
        async def step(self, ctx):
            if ctx.step == 1:
                return await super().step(ctx)
            await started.wait()
            raise ValueError("parent failed during evaluation")

    root = LayerDefinition(
        "root",
        {},
        Parent,
        x={"episode": Episode()},
        inner={"slow": InnerLayer(LayerDefinition("slow", {}, Slow))},
        controls=Controls(max_steps=2, await_x=False),
        budget=Budget({"cost_usd": Limit(5)}),
    )
    exp = Experiment(tmp_path)
    result = await asyncio.wait_for(exp.run(root), 3)
    assert result.status == "budget_exhausted" and result.cost["cost_usd"] == 20
    events = list(exp.store.events())
    assert any(e["type"] == "run.error" and "parent failed" in e["error"] for e in events)
    assert [e["type"] for e in events[-2:]] == ["run.finished", "experiment.finished"]
    assert await exp.run(root, resume=True) == result


async def test_unencodable_metadata_rejects_entire_batch(tmp_path):
    class BadBatch(MethodBase):
        async def step(self, ctx):
            return Commit([Candidate({}), Candidate({}, metadata={"nested": {(1, 2): 3}})])

    exp = Experiment(tmp_path)
    definition = LayerDefinition("test", {}, BadBatch)
    result = await exp.run(definition)
    assert result.status == "failed" and not result.candidates
    assert not any(e["type"] == "commit" for e in exp.store.events())
    assert await exp.run(definition, resume=True) == result
