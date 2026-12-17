"""Failure modes and reproducibility of the four standalone recipe templates."""

import asyncio
import sys
from dataclasses import replace

import pytest

from recipes.accumulation import recipe as acc
from recipes.meta_optimization import recipe as meta
from recipes.single_layer_search import recipe as single
from recipes.test_time_adaptation import recipe as adapt
from recurva import (
    Budget,
    Candidate,
    Commit,
    EvaluationRecord,
    Experiment,
    Limit,
    MethodBase,
    Snapshot,
)


def with_child(layer, name, **changes):
    edge = layer.inner[name]
    return replace(layer, inner={name: replace(edge, **changes)})


async def test_budget_exhaustion_cannot_win(tmp_path):
    layer = meta.definitions()
    policy = replace(layer.inner["inner"].policy, budget=Budget({"evaluations": Limit(6)}))
    exp = Experiment(tmp_path)
    result = await exp.run(with_child(layer, "inner", policy=policy))
    assert result.status == "failed" and not result.retained
    assert all(value is None for value in result.objective_x.values())
    assert any(
        e["type"] == "eval.failed" and "budget_exhausted" in e["error"] for e in exp.store.events()
    )


async def test_only_evaluator_selects_tasks(tmp_path):
    class ExtraField(MethodBase):
        async def step(self, ctx):
            params = {"initial_step": 20, "decay": 0.3, "task": "a"}
            return Commit([Candidate({"meta": ctx.put_json(params)})], stop=True)

    exp = Experiment(tmp_path)
    result = await exp.run(replace(meta.definitions(), method=ExtraField))
    assert result.status == "stopped"
    actual = [
        (e["label"], e["params"]["task"])
        for e in exp.store.events()
        if e["type"] == "run.started" and e["layer"] == "inner"
    ]
    assert sorted(actual) == [(t, t) for t in sorted(meta.TRAIN_TASKS + meta.HELDOUT_TASKS)]


@pytest.mark.parametrize("tasks", [[], ["a", "a"], ["a", "e"]])
def test_reject_invalid_task_splits(monkeypatch, tasks):
    monkeypatch.setattr(meta, "TRAIN_TASKS", tasks)
    with pytest.raises(ValueError):
        meta.definitions()


async def test_partial_inner_y_cannot_win(tmp_path):
    class MissingGrade(meta.Accuracy):
        async def evaluate(self, cand, ctx):
            if ctx.params["task"] == "e" and cand.index == 0:
                raise ValueError("grading failed")
            return await super().evaluate(cand, ctx)

    child = replace(meta.inner_layer(), y={"heldout": MissingGrade("heldout")})
    layer = with_child(meta.definitions(), "inner", definition=child)
    result = await Experiment(tmp_path).run(layer)
    assert result.status == "failed" and not result.retained


async def test_feedback_order_does_not_change_meta_winner(tmp_path):
    class Delayed(meta.Accuracy):
        async def evaluate(self, cand, ctx):
            if cand.step == 1 and cand.index == 0:
                await asyncio.sleep(0.005)
            return await super().evaluate(cand, ctx)

    reference = await Experiment(tmp_path / "normal").run(meta.definitions())
    child = replace(meta.inner_layer(), x={"train": Delayed("train")})
    layer = with_child(meta.definitions(), "inner", definition=child)
    result = await Experiment(tmp_path / "delayed").run(layer)
    assert reference.status == result.status == "completed"
    assert result.objective_y == reference.objective_y
    assert result.retained == reference.retained


async def test_accumulation_uses_all_lessons_and_distinct_proposals(tmp_path):
    exp = Experiment(tmp_path)
    result = await exp.run(acc.definitions())
    assert result.status == "completed"
    groups = {}
    for event in exp.store.events():
        if event["type"] == "commit" and event["layer"] == "task":
            groups.setdefault(event["run"], []).append(event["candidate"])

    passes = [
        [exp.store.read_json(Snapshot.from_json(c["targets"]["strategy"]))["passes"] for c in group]
        for group in groups.values()
    ]
    assert len(passes) == 3 and all(len(set(row)) == 3 for row in passes)
    lessons = exp.store.read_json(result.outputs["library"])["lessons"]
    average = sum(lesson["passes_per_item"] for lesson in lessons[:2]) / 2
    assert passes[2][0] == round(average * len(acc.STREAM["t3"]))


async def test_failed_child_cannot_publish_a_lesson(tmp_path):
    class Failed(acc.AdaptWithLibrary):
        async def finalize(self, ctx):
            raise RuntimeError("failed after emitting lesson")

    child = replace(acc.task_layer(), method=Failed)
    layer = with_child(acc.definitions(), "task", definition=child)
    result = await Experiment(tmp_path).run(layer)
    assert result.status == "failed" and "library" not in result.outputs
    assert result.cost["child_runs"] == 1


@pytest.mark.parametrize(
    ("factory", "params"),
    [
        (single.definitions, {}),
        (meta.inner_layer, {"task": "a"}),
        (adapt.definitions, {}),
        (acc.task_layer, {"task": "t1"}),
        (meta.definitions, {}),
    ],
)
async def test_failed_feedback_has_context(factory, params, tmp_path):
    class Broken:
        async def evaluate(self, cand, ctx):
            raise RuntimeError("missing evidence")

    layer = factory()
    layer = replace(layer, x={name: Broken() for name in layer.x})
    exp = Experiment(tmp_path)
    result = await exp.run(layer, params=params)
    assert result.status == "failed"
    assert result.candidates[0].id in result.error
    assert any(
        e["type"] == "eval.failed" and "missing evidence" in e["error"] for e in exp.store.events()
    )


@pytest.mark.parametrize("module", [single, adapt, acc, meta])
def test_cli_exits_unsuccessfully_on_method_error(module, monkeypatch, tmp_path):
    class Broken(MethodBase):
        async def step(self, ctx):
            raise RuntimeError("method failed")

    layer = replace(module.definitions(), method=Broken)
    monkeypatch.setattr(module, "definitions", lambda: layer)
    monkeypatch.setattr(sys, "argv", ["recipe", "--out", str(tmp_path)])
    with pytest.raises(SystemExit, match="method failed") as exc:
        module.main()
    assert exc.value.code != 0


async def test_resume_inside_meta_child(tmp_path):
    """Simulate loss of the process while outer candidates are still being evaluated."""
    exp = Experiment(tmp_path)
    reference = await exp.run(meta.definitions())
    assert reference.status == "completed"
    events = list(exp.store.events())
    child = next(
        e["run"]
        for e in events
        if e["type"] == "run.started" and e["label"] == "f" and e["params"]["initial_step"] == 20
    )
    cut = next(
        i
        for i, e in enumerate(events)
        if e["type"] == "step.committed" and e["run"] == child and e["step"] == 2
    )
    path = exp.store.events_path
    path.write_bytes(b"".join(path.read_bytes().splitlines(keepends=True)[: cut + 1]))
    resumed = await Experiment(tmp_path).run(meta.definitions(), resume=True)
    assert resumed.status == reference.status
    assert resumed.candidates == reference.candidates
    assert resumed.objective_x == reference.objective_x
    assert resumed.objective_y == reference.objective_y
    assert resumed.retained == reference.retained
    assert resumed.cost["child_runs"] == reference.cost["child_runs"]


async def test_single_layer_breaks_ties_in_commit_order(tmp_path):
    class Tied:
        async def evaluate(self, cand, ctx):
            if cand.step == 1 and cand.index == 0:
                await asyncio.sleep(0.005)
            return EvaluationRecord(metrics={"accuracy": 0.5})

    layer = replace(single.definitions(steps=2), x={"train": Tied()})
    result = await Experiment(tmp_path).run(layer)
    assert result.status == "completed"
    assert [c.metadata["threshold"] for c in result.candidates if c.step == 2] == [42, 58]
