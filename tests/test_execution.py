"""One execution, two disclosures: a shared Executor for X and Y."""

from __future__ import annotations

import asyncio
from collections import Counter
from pathlib import Path

from recurva import (
    Candidate,
    Commit,
    Controls,
    EvaluationRecord,
    Experiment,
    LayerDefinition,
    MethodBase,
    primary_metric,
)

EXECUTED: Counter[str] = Counter()
HOLD: dict[str, object] = {}


class Rollout:
    """Stands in for an agent rollout that is also graded."""

    async def execute(self, cand, ctx):
        EXECUTED[cand.id] += 1
        v = ctx.read_json(cand.targets["v"])
        ctx.usage({"input_tokens": 100}, source="executor")
        return {"trajectory": f"did {v}", "output": ctx.put_json({"answer": v}), "grade": v / 10}


class XView:
    async def evaluate(self, cand, ctx):
        ex = await ctx.execution()
        return EvaluationRecord(
            metrics={"delivered": 1.0},
            diagnostics={"trajectory": ex["trajectory"]},
            artifacts={"output": ex["output"]},
        )


class YGrade:
    async def evaluate(self, cand, ctx):
        ex = await ctx.execution()
        if HOLD.get("candidate") == cand.id:
            HOLD.clear()
            HOLD_EXP.pop().interrupt()
            await asyncio.sleep(10)
        return EvaluationRecord(metrics={"reward": ex["grade"]})


HOLD_EXP: list[Experiment] = []
SEEN_PAYLOADS: list[dict] = []


class M(MethodBase):
    async def step(self, ctx):
        for v in ctx.feedback.views():
            SEEN_PAYLOADS.append(dict(v.payload))
        assert not hasattr(ctx, "execution")
        return Commit([Candidate({"v": ctx.put_json(ctx.step)})])


def layer() -> LayerDefinition:
    return LayerDefinition(
        name="exec",
        targets={"v": 0},
        method=M,
        execute=Rollout(),
        x={"x": XView()},
        y={"y": YGrade()},
        objective_y=primary_metric("reward"),
        controls=Controls(max_steps=3),
    )


async def test_each_candidate_executes_once_for_x_and_y(tmp_path: Path):
    EXECUTED.clear()
    SEEN_PAYLOADS.clear()
    result = await Experiment(tmp_path).run(layer())
    assert result.status == "completed"
    assert all(n == 1 for n in EXECUTED.values()) and len(EXECUTED) == 3
    assert result.objective_y == {f"exec-1/s{i}/c0": i / 10 for i in (1, 2, 3)}
    # the Method saw the X disclosure (trajectory) but never the grade
    assert SEEN_PAYLOADS and all("grade" not in str(p) for p in SEEN_PAYLOADS)
    assert all(p["x"]["diagnostics"]["trajectory"].startswith("did") for p in SEEN_PAYLOADS)
    # executor usage is visible (not sealed); the result itself is logged sealed
    events = list(Experiment(tmp_path).store.events())
    assert any(
        e["type"] == "usage" and e["source"] == "executor" and not e["sealed"] for e in events
    )
    executions = [e for e in events if e["type"] == "execution.finished"]
    assert executions and all(e["sealed"] for e in executions)


async def test_resume_reuses_logged_execution(tmp_path: Path):
    EXECUTED.clear()
    exp = Experiment(tmp_path)
    HOLD.update(candidate="exec-1/s2/c0")
    HOLD_EXP[:] = [exp]
    first = await exp.run(layer())
    assert first.status == "cancelled"
    assert EXECUTED["exec-1/s2/c0"] == 1  # executed; X done; Y interrupted
    resumed = await Experiment(tmp_path).run(layer(), resume=True)
    assert resumed.status == "completed"
    assert EXECUTED["exec-1/s2/c0"] == 1  # Y finished from the logged execution
    assert resumed.objective_y["exec-1/s2/c0"] == 0.2
