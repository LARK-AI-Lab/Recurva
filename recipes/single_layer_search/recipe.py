"""单层搜索：X 引导搜索，Y（留出数据）做验证和保留。

    .venv/bin/python -m recipes.single_layer_search.recipe --out /tmp/sls

玩具任务：为一维阈值分类器找阈值。target 是 {"threshold": t}。
"""

from __future__ import annotations

import argparse
import asyncio
import random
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
    retain_best,
)

TRUE_THRESHOLD = 63.0


def make_cases(seed: int, n: int) -> list[tuple[float, bool]]:
    """# 替换：真实任务的训练 / 留出 case。"""
    rng = random.Random(seed)
    cases = []
    for _ in range(n):
        x = rng.uniform(0, 100)
        label = x >= TRUE_THRESHOLD
        if rng.random() < 0.05:  # a little label noise
            label = not label
        cases.append((x, label))
    return cases


class Accuracy:
    """Evaluator：在一组 case 上评估候选阈值。X 和 Y 用同一个类、不同的数据。"""

    def __init__(self, cases: list[tuple[float, bool]], *, per_case: bool) -> None:
        self.cases = cases
        self.per_case = per_case  # X 给出逐 case 反馈；Y 只给一个数

    async def evaluate(self, cand, ctx):
        t = float(ctx.read_json(cand.targets["policy"])["threshold"])
        results = [((x >= t) == label, x, label) for x, label in self.cases]
        acc = sum(ok for ok, _, _ in results) / len(results)
        cases = (
            [{"x": round(x, 2), "label": label} for ok, x, label in results if not ok]
            if self.per_case
            else []
        )
        return EvaluationRecord(metrics={"accuracy": acc}, cases=cases)


class CoordinateSearch(MethodBase):
    """Method：围绕目前 X 最好的阈值做搜索，步长逐步缩小。

    第 1 步同时提交 base，这样 Y 上就有了基线可以比较。
    """

    def __init__(self) -> None:
        self.step_size = 16.0

    def state(self):
        return {"step_size": self.step_size}

    def load_state(self, state):
        self.step_size = float(state["step_size"])

    async def step(self, ctx):
        views = ctx.feedback.views()  # 只有 X；Method 看不到 Y
        if views:
            by_id = {c.id: c for c in ctx.candidates()}
            best = max(views, key=lambda v: v.payload["train"]["metrics"]["accuracy"])
            center = float(ctx.read_json(by_id[best.candidate_id].targets["policy"])["threshold"])
            self.step_size /= 2
        else:
            center = float(ctx.read_json(ctx.targets.base("policy"))["threshold"])
        proposals = [("lower", center - self.step_size), ("upper", center + self.step_size)]
        if not views:
            proposals.insert(0, ("center", center))  # the base, as a Y baseline
        ctx.metric("search/step_size", self.step_size)  # DIY 指标：搜索步长的变化
        # 候选名用稳定的角色（center / lower / upper），各自连成一条曲线；具体取值放 metadata
        return Commit(
            [
                Candidate(
                    {"policy": ctx.put_json({"threshold": t})}, name=role, metadata={"threshold": t}
                )
                for role, t in proposals
            ]
        )


def definitions(steps: int = 6) -> LayerDefinition:
    return LayerDefinition(
        name="search",
        goal="Find the classification threshold.",
        targets={"policy": {"threshold": 50.0}},
        method=CoordinateSearch,
        x={"train": Accuracy(make_cases(1, 60), per_case=True)},
        y={"heldout": Accuracy(make_cases(2, 60), per_case=False)},
        objective_x=primary_metric("accuracy"),
        objective_y=primary_metric("accuracy"),
        retention=retain_best,  # 按 Y 保留最好的候选（开发者可见，Method 不可见）
        controls=Controls(max_steps=steps),
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    result = asyncio.run(Experiment(args.out).run(definitions()))
    by_id = {c.id: c for c in result.candidates}
    retained = [by_id[r].metadata["threshold"] for r in result.retained]
    print("status:", result.status, "retained threshold:", retained)


if __name__ == "__main__":
    main()
