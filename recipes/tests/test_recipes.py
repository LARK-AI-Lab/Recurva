"""The recipes are templates users copy, so they must keep running.

Each case asserts the property that defines its pattern, not just that it ran —
a recipe that still completes while having lost its X/Y discipline is broken in
the way that matters.
"""

import asyncio
from pathlib import Path

import pytest

from recipes.accumulation import recipe as accumulation
from recipes.meta_optimization import recipe as meta_optimization
from recipes.single_layer_search import recipe as single_layer_search
from recipes.test_time_adaptation import recipe as test_time_adaptation
from recurva import Experiment, RunResult, Store


async def _run(module, tmp_path: Path, name: str) -> RunResult:
    result = await Experiment(tmp_path / name).run(module.definitions())
    assert result.status in ("completed", "stopped"), result.error
    return result


async def test_single_layer_search_verifies_on_held_out_data(tmp_path: Path):
    """Pattern: search guided by X, verified and retained by a held-out Y."""
    r = await _run(single_layer_search, tmp_path, "sls")

    assert r.retained, "retain_best should keep the best candidate"
    assert set(r.objective_x) and set(r.objective_y), "both suites must produce objectives"
    # Retained by Y, which need not be the last candidate. Scores tie here, and
    # retain_best keeps the first of a tie, so compare the value, not the id.
    scores = [v for v in r.objective_y.values() if v is not None]
    assert r.objective_y[r.retained[0]] == max(scores)
    assert r.retained[0] != r.candidates[-1].id


async def test_test_time_adaptation_keeps_its_own_choice(tmp_path: Path):
    """Pattern: score-blind. X carries evidence only and Y never overrides the Method."""
    r = await _run(test_time_adaptation, tmp_path, "tta")

    assert r.retained == [], "retain_none must not retain on Y"
    assert r.outputs.get("adopted"), "the Method records the candidate it adopted itself"
    assert any(r.objective_y.values()), "Y is still computed and sealed"
    for records in r.x.values():
        for rec in records.values():
            assert "grade" not in rec.metrics, "the graded score must not reach an X suite"


async def test_accumulation_outer_layer_is_unverified(tmp_path: Path):
    """Pattern: the outer layer accumulates; it has no Y, so it claims nothing."""
    r = await _run(accumulation, tmp_path, "acc")

    store = Store(tmp_path / "acc")
    lessons = [r.x[c.id]["episode"].diagnostics["lesson"] for c in r.candidates]
    assert len(lessons) == len(accumulation.STREAM)
    for i, candidate in enumerate(r.candidates):
        assert store.read_json(candidate.targets["library"])["lessons"] == lessons[:i]
    assert store.read_json(r.outputs["library"])["lessons"] == lessons
    assert r.y == {}, "the outer layer deliberately has no Y"
    assert r.cost.get("child_runs", 0) >= 1, "each task runs an inner layer"


async def test_meta_optimization_verifies_the_improvement_process(tmp_path: Path):
    """Pattern: both layers have their own X and Y, so the outer gain is verifiable."""
    r = await _run(meta_optimization, tmp_path, "meta")

    assert len(r.candidates) == len({c.targets["meta"] for c in r.candidates}) == 8
    assert r.cost["child_runs"] == len(r.candidates) * len(meta_optimization.TASKS)
    for candidate in r.candidates:
        cid = candidate.id
        for record, tasks, score in (
            (r.x[cid]["train_tasks"], meta_optimization.TRAIN_TASKS, r.objective_x[cid]),
            (r.y[cid]["heldout_tasks"], meta_optimization.HELDOUT_TASKS, r.objective_y[cid]),
        ):
            assert [case["task"] for case in record.cases] == tasks
            scores = [case["inner_delivered_y"] for case in record.cases]
            assert score == pytest.approx(sum(scores) / len(tasks))
            assert record.metrics["inner_delivered_y_spread"] == max(scores) - min(scores)
    assert r.retained == [max(r.objective_y, key=r.objective_y.get)]


@pytest.mark.parametrize(
    "module",
    [single_layer_search, test_time_adaptation, accumulation, meta_optimization],
    ids=lambda m: m.__name__.split(".")[1],
)
def test_every_recipe_offers_the_documented_entry_points(module):
    """recipes/README.md promises definitions(...) and a main() with --out."""
    assert callable(module.definitions) and callable(module.main)
    module.definitions().validate()


@pytest.mark.parametrize(
    ("define", "params"),
    [
        (single_layer_search.definitions, {}),
        (test_time_adaptation.definitions, {}),
        (accumulation.definitions, {}),
        (meta_optimization.inner_layer, {"task": "a"}),
        (meta_optimization.definitions, {}),
    ],
    ids=["single-layer", "adaptation", "accumulation", "meta-inner", "meta-outer"],
)
async def test_resume_after_two_steps_matches_uninterrupted_run(
    tmp_path, monkeypatch, define, params
):
    reference = await Experiment(tmp_path / "reference").run(define(), params=params)
    assert reference.status in ("completed", "stopped")
    folder = tmp_path / "interrupted"
    exp = Experiment(folder)
    layer = define()
    step = layer.method.step

    async def interrupt_before_third_step(self, ctx):
        if ctx.step == 3:
            exp.interrupt()
            await asyncio.sleep(0)
        return await step(self, ctx)

    with monkeypatch.context() as patch:
        patch.setattr(layer.method, "step", interrupt_before_third_step)
        interrupted = await exp.run(layer, params=params)
        assert interrupted.status == "cancelled"

    resumed = await Experiment(folder).run(define(), params=params, resume=True)
    assert resumed.status == reference.status
    assert resumed.candidates == reference.candidates
    assert resumed.objective_x == reference.objective_x
    assert resumed.objective_y == reference.objective_y
    assert resumed.retained == reference.retained
    assert resumed.outputs == reference.outputs
