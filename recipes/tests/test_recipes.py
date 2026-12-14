"""The recipes are templates users copy, so they must keep running.

Each case asserts the property that defines its pattern, not just that it ran —
a recipe that still completes while having lost its X/Y discipline is broken in
the way that matters.
"""

from pathlib import Path

import pytest

from recipes.accumulation import recipe as accumulation
from recipes.meta_optimization import recipe as meta_optimization
from recipes.single_layer_search import recipe as single_layer_search
from recipes.test_time_adaptation import recipe as test_time_adaptation
from recurva import Experiment, RunResult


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
    assert r.retained[0] != max(r.objective_y), "the best Y is not simply the latest step"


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

    assert r.y == {}, "the outer layer deliberately has no Y"
    assert r.cost.get("child_runs", 0) >= 1, "each task runs an inner layer"


async def test_meta_optimization_verifies_the_improvement_process(tmp_path: Path):
    """Pattern: both layers have their own X and Y, so the outer gain is verifiable."""
    r = await _run(meta_optimization, tmp_path, "meta")

    assert r.retained, "the outer layer retains by its own held-out Y"
    assert set(r.objective_x) and set(r.objective_y)
    assert r.cost.get("child_runs", 0) >= 1, "evaluating a meta candidate runs a whole inner layer"


@pytest.mark.parametrize(
    "module",
    [single_layer_search, test_time_adaptation, accumulation, meta_optimization],
    ids=lambda m: m.__name__.split(".")[1],
)
def test_every_recipe_offers_the_documented_entry_points(module):
    """recipes/README.md promises definitions(...) and a main() with --out."""
    assert callable(module.definitions) and callable(module.main)
    module.definitions().validate()
