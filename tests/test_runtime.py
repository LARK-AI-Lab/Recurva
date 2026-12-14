"""Acceptance tests for Recurva."""

from __future__ import annotations

import time
from pathlib import Path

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
from recurva.report import load, tree_text, write_csv, write_html

# ---------------------------------------------------------------------------
# A two-layer "minimal RSI": the outer layer searches a meta parameter (step
# size); every outer candidate is evaluated by running a fresh inner search
# that uses that step size.


TARGET = 17


class InnerMethod(MethodBase):
    """Move the guess toward the X feedback direction by the selected step size."""

    def __init__(self) -> None:
        self.seen_payload_keys: set[str] = set()

    async def step(self, ctx):
        guess = ctx.read_json(ctx.targets.base("guess"))
        views = ctx.feedback.views()
        for v in views:
            self.seen_payload_keys |= set(v.payload)
        if views:
            last = views[-1].payload["calib"]["diagnostics"]
            guess = last["guess"] + ctx.params["step_size"] * last["direction"]
        else:
            guess = guess + ctx.params["step_size"]
        INNER_SEEN.append(self.seen_payload_keys)
        return Commit([Candidate({"guess": ctx.put_json(guess)})])


INNER_SEEN: list[set[str]] = []


class Calib:
    """Visible X: distance plus a direction hint."""

    async def evaluate(self, cand, ctx):
        g = ctx.read_json(cand.targets["guess"])
        return EvaluationRecord(
            metrics={"score": -abs(g - TARGET)},
            diagnostics={"guess": g, "direction": 1 if g < TARGET else -1},
        )


class Heldout:
    """Sealed Y: a slightly different target."""

    async def evaluate(self, cand, ctx):
        g = ctx.read_json(cand.targets["guess"])
        return EvaluationRecord(metrics={"score": -abs(g - (TARGET + 1))})


def inner_layer(steps: int = 4, budget: Budget | None = None) -> LayerDefinition:
    return LayerDefinition(
        name="inner",
        targets={"guess": 0},
        method=InnerMethod,
        x={"calib": Calib()},
        y={"heldout": Heldout()},
        objective_x=primary_metric("score"),
        objective_y=primary_metric("score"),
        controls=Controls(max_steps=steps),
        params={"step_size": 1},
        budget=budget or Budget(),
    )


class OuterMethod(MethodBase):
    async def step(self, ctx):
        meta = ctx.read_json(ctx.targets.base("meta"))
        views = ctx.feedback.views()
        if views:
            best = max(views, key=lambda v: v.payload["episode"]["metrics"]["inner_best_y"])
            meta = {"step_size": best.payload["episode"]["diagnostics"]["step_size"] * 2}
        return Commit([Candidate({"meta": ctx.put_json(meta)}, name=f"step{meta['step_size']}")])


class Episode:
    """Trusted outer evaluator: run a fresh inner improvement process."""

    def __init__(self, observe: frozenset[str]) -> None:
        self.observe = observe

    async def evaluate(self, cand, ctx):
        meta = ctx.read_json(cand.targets["meta"])
        child = await ctx.children.run(
            "inner", params={"step_size": meta["step_size"]}, label=f"step={meta['step_size']}"
        )
        best = max(v for v in child["objective_y"].values() if v is not None)
        return EvaluationRecord(
            metrics={"inner_best_y": best},
            diagnostics={"step_size": meta["step_size"], "child": child.run_id},
        )


def outer_layer(
    observe=frozenset({"status", "retained", "y", "cost"}), outer_steps=3
) -> LayerDefinition:
    return LayerDefinition(
        name="outer",
        targets={"meta": {"step_size": 1}},
        method=OuterMethod,
        x={"episode": Episode(observe)},
        objective_x=primary_metric("inner_best_y"),
        controls=Controls(max_steps=outer_steps),
        inner={"inner": InnerLayer(inner_layer(), NestingPolicy(observe=observe))},
    )


async def test_two_layer_minimal_rsi_runs_in_seconds(tmp_path: Path):
    INNER_SEEN.clear()
    started = time.monotonic()
    result = await Experiment(tmp_path).run(outer_layer())
    elapsed = time.monotonic() - started
    assert result.status == "completed"
    assert result.steps == 3
    assert len(result.candidates) == 3
    assert elapsed < 10, f"two-layer run took {elapsed:.1f}s"
    # outer search doubled the step size from the best observed episode
    sizes = [r["episode"].diagnostics["step_size"] for r in result.x.values()]
    assert sizes == [1, 2, 4]
    # each outer candidate ran exactly one inner LayerRun with 4 steps
    runs, roots = load(tmp_path)
    inner = [r for r in runs.values() if r.layer == "inner"]
    assert len(inner) == 3 and all(r.steps == 4 and r.parent == roots[0] for r in inner)
    assert all(r.kind == "trusted-evaluation" for r in inner)
    # inner retention used sealed Y and is recorded for the developer
    assert all(r.retained for r in inner)


async def test_method_never_sees_its_own_y(tmp_path: Path):
    INNER_SEEN.clear()
    await Experiment(tmp_path).run(inner_layer())
    keys = set().union(*INNER_SEEN)
    assert keys == {"calib"}  # only X suites appear in feedback views


async def test_parent_cannot_read_child_y_without_grant(tmp_path: Path):
    layer = outer_layer(observe=frozenset({"status", "retained"}), outer_steps=1)
    result = await Experiment(tmp_path).run(layer)
    # The Episode evaluator indexed child["objective_y"] -> KeyError -> eval failed
    assert result.status == "completed"
    assert result.x == {result.candidates[0].id: {}}
    failed = [e for e in Experiment(tmp_path).store.events() if e["type"] == "eval.failed"]
    assert failed and "not granted" in failed[0]["error"]


async def test_hard_budget_stops_only_the_exhausted_subtree(tmp_path: Path):
    layer = inner_layer(steps=50, budget=Budget({"evaluations": Limit(6)}))
    result = await Experiment(tmp_path).run(layer)
    assert result.status == "budget_exhausted"
    # in-flight X and Y evaluations of the crossing step are still accounted
    assert 6 < result.cost["evaluations"] <= 8
    events = list(Experiment(tmp_path).store.events())
    assert any(e["type"] == "budget.exhausted" for e in events)


async def test_soft_budget_only_warns(tmp_path: Path):
    layer = inner_layer(steps=3, budget=Budget({"evaluations": Limit(1, "soft")}))
    result = await Experiment(tmp_path).run(layer)
    assert result.status == "completed"
    events = [e for e in Experiment(tmp_path).store.events() if e["type"] == "budget.warning"]
    assert len(events) == 1


async def test_method_error_fails_run_with_traceback(tmp_path: Path):
    class Broken(MethodBase):
        async def step(self, ctx):
            raise RuntimeError("boom")

    layer = LayerDefinition(name="broken", targets={"t": 1}, method=Broken)
    result = await Experiment(tmp_path).run(layer)
    assert result.status == "failed" and "boom" in (result.error or "")
    err = [e for e in Experiment(tmp_path).store.events() if e["type"] == "run.error"]
    assert err and "Traceback" in err[0]["traceback"]


async def test_mutation_boundary_rejects_candidate(tmp_path: Path):
    class Grow(MethodBase):
        async def step(self, ctx):
            return Commit([Candidate({"t": ctx.put_json(100)})])

    layer = LayerDefinition(
        name="bounded",
        targets={"t": 1},
        method=Grow,
        mutation_boundary={"t": lambda base, new: "too large"},
    )
    result = await Experiment(tmp_path).run(layer)
    assert result.status == "failed" and "mutation boundary" in (result.error or "")


async def test_report_tree_csv_html(tmp_path: Path):
    await Experiment(tmp_path / "exp").run(outer_layer(outer_steps=2))
    runs, roots = load(tmp_path / "exp")
    text = tree_text(runs, roots)
    assert "outer-1" in text and "inner-" in text
    assert write_csv(runs, tmp_path / "m.csv") > 0
    write_html(runs, roots, tmp_path / "r.html")
    assert "<svg" in (tmp_path / "r.html").read_text()


def test_definition_validation():
    with pytest.raises(ValueError):
        LayerDefinition(name="x", targets={}, method=None).validate()
    with pytest.raises(ValueError):
        LayerDefinition(name="x", targets={}, method=MethodBase, y={"h": Heldout()}).validate()


async def test_report_costs_latency_and_liveness(tmp_path: Path):
    import asyncio

    from recurva import FakeProvider
    from recurva.report import cost_lines, latency_lines

    class Chatty(MethodBase):
        async def step(self, ctx):
            await ctx.chat([{"role": "user", "content": "hello " * 20}])
            return Commit([Candidate({"guess": ctx.put_json(ctx.step)})])

    layer = LayerDefinition(
        name="chatty",
        targets={"guess": 0},
        method=Chatty,
        x={"calib": Calib()},
        controls=Controls(max_steps=3),
    )
    exp = Experiment(tmp_path, models={"default": FakeProvider(lambda m, k: "ok")})
    await exp.run(layer)
    runs, roots = load(tmp_path)
    costs = "\n".join(cost_lines(runs))
    assert "model:default: input_tokens=" in costs and "model_calls=3" in costs
    assert "steps=3" in costs  # every dimension is shown
    assert latency_lines(runs)[0].startswith("model calls: n=3")

    # a run interrupted mid-step reads as "running ... idle" until resumed
    class Slow(MethodBase):
        async def step(self, ctx):
            if ctx.step == 2:
                exp2.interrupt()
                await asyncio.sleep(5)
            return Commit([Candidate({"guess": ctx.put_json(1)})])

    exp2 = Experiment(tmp_path / "live")
    await exp2.run(
        LayerDefinition(
            name="slow", targets={"guess": 0}, method=Slow, controls=Controls(max_steps=3)
        )
    )
    runs, roots = load(tmp_path / "live")
    assert runs[roots[0]].status == "cancelled" and runs[roots[0]].steps == 2
