"""TensorBoard export of the event log (curves)."""

from __future__ import annotations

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
from recurva.store import Store

pytest.importorskip("tensorboardX")
from tensorboard.backend.event_processing.event_accumulator import EventAccumulator  # noqa: E402

from recurva.tensorboard import Exporter, export  # noqa: E402


class Inner(MethodBase):
    async def step(self, ctx):
        ctx.metric("search/guess", ctx.step * 10)  # DIY metric, step defaults to ctx.step
        return Commit([Candidate({"v": ctx.put_json(ctx.step)})])


class Score:
    async def evaluate(self, cand, ctx):
        v = ctx.read_json(cand.targets["v"])
        ctx.usage({"input_tokens": 100, "output_tokens": 10, "model_calls": 1}, source="fake")
        if ctx.role == "y":
            ctx.metric("judge/confidence", 0.9)  # sealed DIY metric
        return EvaluationRecord(metrics={"score": float(v)})


class Outer(MethodBase):
    async def step(self, ctx):
        return Commit([Candidate({"k": ctx.put_json(ctx.step)}, name=f"o{ctx.step}")])


class Episode:
    async def evaluate(self, cand, ctx):
        a = await ctx.children.run("inner", label="a")
        b = await ctx.children.run("inner", label="b")
        best = max(max(c["objective_y"].values()) for c in (a, b))
        return EvaluationRecord(metrics={"best": best})


def layer() -> LayerDefinition:
    inner = LayerDefinition(
        name="inner",
        targets={"v": 0},
        method=Inner,
        x={"calib": Score()},
        y={"heldout": Score()},
        objective_x=primary_metric("score"),
        objective_y=primary_metric("score"),
        controls=Controls(max_steps=3),
    )
    return LayerDefinition(
        name="outer",
        targets={"k": 0},
        method=Outer,
        x={"episode": Episode()},
        objective_x=primary_metric("best"),
        controls=Controls(max_steps=2),
        inner={"inner": InnerLayer(inner, NestingPolicy(observe=frozenset({"status", "y"})))},
    )


def scalars(path: Path) -> dict[str, list[tuple[int, float]]]:
    acc = EventAccumulator(str(path))
    acc.Reload()
    return {tag: [(e.step, e.value) for e in acc.Scalars(tag)] for tag in acc.Tags()["scalars"]}


async def test_export_layout_by_layer_level(tmp_path: Path):
    await Experiment(tmp_path / "exp").run(layer())
    logdir = export(tmp_path / "exp")
    # the outer layer is level 1, the innermost level 0
    assert sorted(p.name for p in logdir.iterdir() if p.is_dir()) == ["layer_0", "layer_1"]
    outer = scalars(logdir / "layer_1" / "outer-1")
    inner_runs = sorted((logdir / "layer_0").iterdir())
    assert len(inner_runs) == 4  # 2 outer steps x 2 children
    inner = scalars(inner_runs[0])
    assert all(tag.startswith("layer_0/") for tag in inner)
    assert all(tag.startswith("layer_1/") for tag in outer)

    # Metrics X / Y per candidate name (stable slot "c0") and the main curve, x = step
    assert inner["layer_0/metrics_x/calib/score/c0"] == [(1, 1.0), (2, 2.0), (3, 3.0)]
    assert inner["layer_0/metrics_x/calib/score/main"] == [(1, 1.0), (2, 2.0), (3, 3.0)]
    assert [v for _, v in inner["layer_0/metrics_y/heldout/score/main"]] == [1.0, 2.0, 3.0]
    assert [v for _, v in inner["layer_0/objective_y/main"]] == [1.0, 2.0, 3.0]
    # layer basics per step
    assert [s for s, _ in inner["layer_0/basics/step_seconds"]] == [1, 2, 3]
    assert [v for _, v in inner["layer_0/basics/input_tokens"]] == [200.0, 200.0, 200.0]
    assert [v for _, v in outer["layer_1/basics/child_runs"]] == [2.0, 2.0]
    usage = inner["layer_0/usage_cumulative/input_tokens"]
    assert [v for _, v in usage] == [100, 200, 300, 400, 500, 600]
    assert len({step for step, _ in usage}) == 6
    assert "layer_1/usage_cumulative/input_tokens" not in outer
    assert outer["layer_1/usage_subtree_cumulative/input_tokens"][-1][1] == 2400
    assert outer["layer_1/usage_cumulative/child_runs"][-1][1] == 4
    # DIY metrics: visible and sealed groups
    assert [v for _, v in inner["layer_0/custom/search/guess"]] == [10.0, 20.0, 30.0]
    assert "layer_0/custom_sealed/judge/confidence" in inner
    # named outer candidates "o1", "o2": one curve each, plus main
    assert outer["layer_1/metrics_x/episode/best/o1"] == [(1, 3.0)]
    assert [v for _, v in outer["layer_1/metrics_x/episode/best/main"]] == [3.0, 3.0]


class Pair(MethodBase):
    async def step(self, ctx):
        return Commit(
            [
                Candidate({"v": ctx.put_json(ctx.step)}, name="low"),
                Candidate({"v": ctx.put_json(ctx.step * 10)}, name="high", main=True),
            ]
        )


async def test_multiple_candidates_per_step_and_main(tmp_path: Path):
    defn = LayerDefinition(
        name="pair",
        targets={"v": 0},
        method=Pair,
        x={"x": Score()},
        controls=Controls(max_steps=2),
    )
    await Experiment(tmp_path / "exp").run(defn)
    tags = scalars(export(tmp_path / "exp") / "layer_0" / "pair-1")
    assert tags["layer_0/metrics_x/x/score/low"] == [(1, 1.0), (2, 2.0)]
    assert tags["layer_0/metrics_x/x/score/high"] == [(1, 10.0), (2, 20.0)]
    assert tags["layer_0/metrics_x/x/score/main"] == [(1, 10.0), (2, 20.0)]


async def test_at_most_one_main_candidate(tmp_path: Path):
    class TwoMains(MethodBase):
        async def step(self, ctx):
            snap = ctx.put_json(1)
            return Commit([Candidate({"v": snap}, main=True), Candidate({"v": snap}, main=True)])

    result = await Experiment(tmp_path).run(
        LayerDefinition(name="bad", targets={"v": 0}, method=TwoMains)
    )
    assert result.status == "failed" and "at most one main" in (result.error or "")


async def test_follow_mode_appends_incrementally(tmp_path: Path):
    exp_dir = tmp_path / "exp"
    exporter = Exporter(exp_dir)
    exporter.reset()
    assert exporter.poll() == 0  # no log yet
    await Experiment(exp_dir).run(layer())
    assert exporter.poll() > 0 and exporter.finished
    assert exporter.poll() == 0  # nothing new
    exporter.close()


async def test_follow_continues_after_an_interrupted_and_resumed_experiment(tmp_path: Path):
    """The log of an interrupted run ends with experiment.finished; a resume follows it."""
    exp_dir = tmp_path / "exp"

    class Stop(MethodBase):
        async def step(self, ctx):
            if ctx.step == 2 and not RESUMED:
                holder[0].interrupt()
                import asyncio

                await asyncio.sleep(5)
            return Commit([Candidate({"v": ctx.put_json(ctx.step)})])

    RESUMED = False  # noqa: N806
    holder: list[Experiment] = []
    defn = LayerDefinition(name="s", targets={"v": 0}, method=Stop, controls=Controls(max_steps=3))
    holder.append(Experiment(exp_dir))
    first = await holder[0].run(defn)
    assert first.status == "cancelled"
    exporter = Exporter(exp_dir)
    exporter.reset()
    exporter.poll()
    assert not exporter.finished  # an interrupted run is expected to be resumed
    RESUMED = True  # noqa: N806
    resumed = await Experiment(exp_dir).run(defn, resume=True)
    assert resumed.status == "completed"
    exporter.poll()
    assert exporter.finished
    # a fresh exporter replaying the whole log ends finished only after the resume
    replay = Exporter(exp_dir, tmp_path / "tb2")
    replay.reset()
    replay.poll()
    assert replay.finished
    exporter.close()
    replay.close()
    for path in (exporter.logdir, replay.logdir):
        runs = path / "layer_0" / "s-1"
        assert [s for s, _ in scalars(runs)["layer_0/basics/model_calls"]] == [1, 2, 3]
        acc = EventAccumulator(str(runs))
        acc.Reload()
        assert len(acc.Tensors("layer_0/run_summary/text_summary")) == 1


def test_resumed_event_reopens_follow(tmp_path: Path):
    exporter = Exporter(tmp_path)
    exporter._handle({"type": "experiment.finished", "t": 1.0})
    assert exporter.finished
    exporter._handle({"type": "experiment.resumed", "t": 2.0})
    assert not exporter.finished


def test_interrupted_finish_keeps_following(tmp_path: Path):
    exporter = Exporter(tmp_path)
    exporter._handle({"type": "experiment.finished", "t": 1.0, "interrupted": True})
    assert not exporter.finished


async def test_follow_already_finished_resume(tmp_path: Path):
    await Experiment(tmp_path).run(layer())
    await Experiment(tmp_path).run(layer(), resume=True)
    exporter = Exporter(tmp_path)
    try:
        exporter.reset()
        exporter.poll()
        assert exporter.finished
    finally:
        exporter.close()


@pytest.mark.parametrize("target", ["exp", ".", "shared", "exp/tensorboard"])
def test_export_refuses_overlap_and_unowned_directories(tmp_path: Path, target: str):
    store = Store(tmp_path / "exp")
    store.emit("experiment.started")
    original = store.events_path.read_bytes()
    dest = tmp_path / target
    dest.mkdir(exist_ok=True)
    other = dest / "keep.txt"
    other.write_bytes(b"unrelated")
    with pytest.raises(ValueError):
        export(store.root, dest)
    assert store.events_path.read_bytes() == original
    assert other.read_bytes() == b"unrelated"


def test_export_missing_source_leaves_destination_untouched(tmp_path: Path):
    dest = tmp_path / "tb"
    with pytest.raises(FileNotFoundError):
        export(tmp_path / "absent", dest)
    assert not dest.exists()


def test_export_refuses_directory_link(tmp_path: Path):
    store = Store(tmp_path / "exp")
    store.emit("experiment.started")
    link = tmp_path / "tb"
    try:
        link.symlink_to(store.root, target_is_directory=True)
    except OSError:
        pytest.skip("Cannot create directory links on this system")
    with pytest.raises(ValueError):
        export(store.root, link)
    assert store.events_path.is_file()


def test_export_rejects_path_traversal_in_log(tmp_path: Path):
    store = Store(tmp_path / "exp")
    store.emit("run.started", run="../../escape", layer="x")
    store.emit("run.finished", run="../../escape", status="completed")
    with pytest.raises(ValueError):
        export(store.root, tmp_path / "tb")
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize("change", ["added", "modified", "different_source", "linked"])
def test_reexport_only_replaces_its_own_files(tmp_path: Path, change: str):
    store = Store(tmp_path / "exp")
    store.emit("run.started", run="x-1", layer="x")
    store.emit("metric", run="x-1", step=1, name="count", value=1)
    dest = export(store.root)
    assert export(store.root) == dest
    run = dest / "layer_0" / "x-1"
    assert scalars(run)["layer_0/custom/count"] == [(1, 1)]
    (event_file,) = run.glob("events.out.tfevents.*")
    protected = event_file
    if change == "added":
        protected = run / "events.out.tfevents.unrelated"
        protected.write_bytes(b"unrelated")
    elif change == "modified":
        event_file.write_bytes(b"modified")
    elif change == "linked":
        protected = tmp_path / "original"
        event_file.rename(protected)
        try:
            event_file.symlink_to(protected)
        except OSError:
            pytest.skip("Cannot create links on this system")
    else:
        store = Store(tmp_path / "other")
        store.emit("experiment.started")
    original = protected.read_bytes()
    with pytest.raises(ValueError):
        export(store.root, dest)
    assert protected.read_bytes() == original
    assert event_file.is_file()


@pytest.mark.parametrize(
    "corrupt", [b"broken\n", b"[]\n", b'{"type":"run.started","run":".."}\n', b""]
)
def test_reexport_checks_log_before_removing_prior_export(tmp_path: Path, corrupt: bytes):
    store = Store(tmp_path / "exp")
    store.emit("run.started", run="x-1", layer="x")
    store.emit("run.finished", run="x-1", status="completed")
    dest = export(store.root)
    (previous,) = dest.rglob("events.out.tfevents.*")
    original = previous.read_bytes()
    store.events_path.write_bytes(corrupt)
    with pytest.raises(ValueError):
        export(store.root)
    assert previous.read_bytes() == original


def test_follow_validates_destination_before_waiting_for_source(tmp_path: Path):
    dest = tmp_path / "shared"
    dest.mkdir()
    other = dest / "keep.txt"
    other.write_bytes(b"unrelated")
    with pytest.raises(ValueError):
        Exporter(tmp_path / "not-started", dest).reset()
    assert other.read_bytes() == b"unrelated"
