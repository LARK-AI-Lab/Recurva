"""测试时适配：在同一个实例上改进，Method 只凭执行证据（X）做选择。

    .venv/bin/python -m recipes.test_time_adaptation.recipe --out /tmp/tta

这是 Harness² 内层的骨架。玩具任务：一个固定的乱序列表，target 是
{"passes": n}（冒泡排序的轮数）。一次执行同时产生：
  * X：输出列表和执行轨迹（没有分数）
  * Y：输出与正确答案的吻合度（封存，Method 永远看不到）
"""

from __future__ import annotations

import argparse
import asyncio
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
    retain_none,
)

INSTANCE = [9, 3, 7, 1, 8, 2, 6, 4, 5, 0]  # 替换：真实任务实例（例如一个 benchmark case）


def bubble(values: list[int], passes: int) -> tuple[list[int], list[str]]:
    out, trace = list(values), []
    for p in range(passes):
        swaps = 0
        for i in range(len(out) - 1):
            if out[i] > out[i + 1]:
                out[i], out[i + 1] = out[i + 1], out[i]
                swaps += 1
        trace.append(f"pass {p + 1}: {swaps} swaps")
    return out, trace


class Solve:
    """共享 Executor：执行一次，X 和 Y 各取所需。

    # 替换：真实场景里这里是 agent 在容器中做任务，再由评分器打分。
    """

    async def execute(self, cand, ctx):
        passes = int(ctx.read_json(cand.targets["strategy"])["passes"])
        output, trace = bubble(INSTANCE, passes)
        grade = sum(a == b for a, b in zip(output, sorted(INSTANCE), strict=True)) / len(INSTANCE)
        return {"output": output, "trace": trace, "grade": grade}


class Evidence:
    """X：执行证据，不含分数。"""

    async def evaluate(self, cand, ctx):
        ex = await ctx.execution()
        return EvaluationRecord(
            metrics={"delivered": 1.0}, diagnostics={"output": ex["output"], "trace": ex["trace"]}
        )


class Grade:
    """Y：同一次执行的评分（封存）。"""

    async def evaluate(self, cand, ctx):
        ex = await ctx.execution()
        return EvaluationRecord(metrics={"grade": ex["grade"]})


def inversions(values: list[int]) -> int:
    return sum(a > b for i, a in enumerate(values) for b in values[i + 1 :])


class AdaptOnInstance(MethodBase):
    """Method：base → 提出变体 → 只看证据（输出里的逆序对）选出采纳的候选。

    这里的"自我判断"相当于 Harness² 里 LLM 只看交付物做的盲选。
    """

    async def step(self, ctx):
        views = {v.candidate_id: v for v in ctx.feedback.views()}
        cands = {c.id: c for c in ctx.candidates()}

        def passes(cid: str) -> int:
            return int(ctx.read_json(cands[cid].targets["strategy"])["passes"])

        if ctx.step == 1:
            return Commit([Candidate({"strategy": ctx.put_json({"passes": 1})}, name="base")])
        if ctx.step == 2:
            base = passes(next(iter(cands)))
            variants = [("plus1", base + 1), ("times4", base * 4)]  # 稳定的角色名
            return Commit(
                [
                    Candidate({"strategy": ctx.put_json({"passes": n})}, name=role)
                    for role, n in variants
                ]
            )

        def self_check(cid: str) -> tuple[int, int]:
            out = views[cid].payload["evidence"]["diagnostics"]["output"]
            return (inversions(out), passes(cid))  # 更少逆序优先，平局取更便宜的

        for cid in views:  # DIY 指标：Method 自己的判断依据（逆序对数），可以和封存的 Y 对比
            ctx.metric(f"self_check/{cands[cid].name}/inversions", self_check(cid)[0])
        adopted = min(views, key=self_check)
        ctx.outputs.update({"adopted": adopted, "adopted_name": cands[adopted].name})
        return Commit([], stop=True, summary={"adopted": cands[adopted].name})


def definitions() -> LayerDefinition:
    return LayerDefinition(
        name="adapt",
        goal="Do as well as possible on this one instance.",
        targets={"strategy": {"passes": 1}},
        method=AdaptOnInstance,
        execute=Solve(),
        x={"evidence": Evidence()},
        y={"grade": Grade()},
        objective_y=primary_metric("grade"),
        retention=retain_none,  # 选择只由 Method 的判断决定；Y 只作为开发者的 oracle
        controls=Controls(max_steps=3),
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    result = asyncio.run(Experiment(args.out).run(definitions()))
    names = {c.id: c.name for c in result.candidates}
    print("adopted:", result.outputs.get("adopted_name"))
    print("sealed Y (developer view):", {names[k]: v for k, v in result.objective_y.items()})


if __name__ == "__main__":
    main()
