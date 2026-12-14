"""元优化：外层优化"内层怎么改进"，两层都有各自独立的 X 和 Y。

    .venv/bin/python -m recipes.meta_optimization.recipe --out /tmp/meta

内层：在一个任务上做单层搜索（阈值分类），搜索行为由元参数
      {"initial_step", "decay"} 控制；X = 训练 case，Y = 留出 case。
外层：搜索元参数。
      X = 用候选元参数在【训练任务】上跑内层，内层保留结果的 Y 的平均值
          （边策略授权子层 Y 给外层的受信任 Evaluator）
      Y = 同一候选在【留出任务】上跑内层的效果，对外层 Method 封存
      retention = 按外层 Y 保留：验证的是"更好的改进过程"。
"""

from __future__ import annotations

import argparse
import asyncio
import random
from pathlib import Path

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
    retain_best,
)

# 替换：真实任务集合。每个任务有自己的训练 / 留出 case；任务本身也分训练 / 留出。
TASKS = {"a": 22.0, "b": 41.0, "c": 58.0, "d": 77.0, "e": 35.0, "f": 66.0}
TRAIN_TASKS = ["a", "b", "c", "d"]
HELDOUT_TASKS = ["e", "f"]


def cases(task: str, split: str, n: int = 50) -> list[tuple[float, bool]]:
    rng = random.Random(f"{task}:{split}")
    threshold = TASKS[task]
    return [(x, x >= threshold) for x in (rng.uniform(0, 100) for _ in range(n))]


# ---------------------------------------------------------------------------
# 内层：单任务搜索（与 single_layer_search 相同的模式，元参数来自外层）


class Accuracy:
    def __init__(self, split: str) -> None:
        self.split = split

    async def evaluate(self, cand, ctx):
        t = float(ctx.read_json(cand.targets["policy"])["threshold"])
        data = cases(ctx.params["task"], self.split)
        acc = sum((x >= t) == label for x, label in data) / len(data)
        return EvaluationRecord(metrics={"accuracy": acc})


class InnerSearch(MethodBase):
    def __init__(self) -> None:
        self.step_size: float | None = None

    async def step(self, ctx):
        if self.step_size is None:
            self.step_size = float(ctx.params["initial_step"])
        views = ctx.feedback.views()
        cands = {c.id: c for c in ctx.candidates()}
        if views:
            best = max(views, key=lambda v: v.payload["train"]["metrics"]["accuracy"])
            center = float(ctx.read_json(cands[best.candidate_id].targets["policy"])["threshold"])
            self.step_size *= float(ctx.params["decay"])
        else:
            center = float(ctx.read_json(ctx.targets.base("policy"))["threshold"])
        proposals = [center - self.step_size, center + self.step_size]
        if not views:
            proposals.insert(0, center)
        return Commit([Candidate({"policy": ctx.put_json({"threshold": t})}) for t in proposals])


def inner_layer() -> LayerDefinition:
    return LayerDefinition(
        name="inner",
        targets={"policy": {"threshold": 50.0}},
        method=InnerSearch,
        x={"train": Accuracy("train")},
        y={"heldout": Accuracy("heldout")},
        objective_x=primary_metric("accuracy"),
        objective_y=primary_metric("accuracy"),
        retention=retain_best,
        controls=Controls(max_steps=3),  # 固定的小预算：元参数决定这 3 步用得好不好
        params={"initial_step": 10.0, "decay": 0.5},
    )


# ---------------------------------------------------------------------------
# 外层：元参数搜索


def delivered_y(child) -> float:
    """内层这次改进最终交付的 Y：被保留候选的 Y；没有保留就用 base 的 Y。"""
    oy = child["objective_y"]
    chosen = child["retained"][0] if child["retained"] else next(iter(oy))
    return float(oy[chosen])


class InnerProcessQuality:
    """外层的受信任 Evaluator：用候选元参数在一组任务上各跑一次内层。

    外层 X 用训练任务，外层 Y 用留出任务（同一个类，不同的任务集）。
    """

    def __init__(self, tasks: list[str]) -> None:
        self.tasks = tasks

    async def evaluate(self, cand, ctx):
        meta = ctx.read_json(cand.targets["meta"])
        children = await ctx.children.gather(
            *(ctx.children.run("inner", params={"task": t, **meta}, label=t) for t in self.tasks)
        )
        per_task = {t: delivered_y(c) for t, c in zip(self.tasks, children, strict=True)}
        # DIY 指标：各任务上内层效果的离散程度（在 Y 的 Evaluator 里会自动封存）
        ctx.metric("inner/delivered_y_spread", max(per_task.values()) - min(per_task.values()))
        return EvaluationRecord(
            metrics={"inner_delivered_y": sum(per_task.values()) / len(per_task)},
            cases=[{"task": t, "inner_delivered_y": v} for t, v in per_task.items()],
        )


class MetaSearch(MethodBase):
    """外层 Method：只看外层 X（训练任务上的内层效果）做搜索。"""

    async def step(self, ctx):
        if ctx.step == 1:
            grid = [
                (f"g{i}", s, d)
                for i, (s, d) in enumerate(((5.0, 0.3), (5.0, 0.8), (20.0, 0.3), (20.0, 0.8)), 1)
            ]
        else:
            cands = {c.id: c for c in ctx.candidates()}
            best = max(
                ctx.feedback.views(),
                key=lambda v: v.payload["train_tasks"]["metrics"]["inner_delivered_y"],
            )
            m = ctx.read_json(cands[best.candidate_id].targets["meta"])
            grid = [
                (role, m["initial_step"] * f, m["decay"])
                for role, f in (("shrink", 0.7), ("grow", 1.4))
            ]
        # 稳定的角色名（g1..g4 / shrink / grow），取值放 metadata
        return Commit(
            [
                Candidate(
                    {"meta": ctx.put_json({"initial_step": s, "decay": d})},
                    name=role,
                    metadata={"initial_step": s, "decay": d},
                )
                for role, s, d in grid
            ]
        )


def definitions() -> LayerDefinition:
    return LayerDefinition(
        name="meta",
        goal="Find search settings that make the inner improvement process deliver more.",
        targets={"meta": {"initial_step": 10.0, "decay": 0.5}},
        method=MetaSearch,
        x={"train_tasks": InnerProcessQuality(TRAIN_TASKS)},
        y={"heldout_tasks": InnerProcessQuality(HELDOUT_TASKS)},  # 对外层 Method 封存
        objective_x=primary_metric("inner_delivered_y"),
        objective_y=primary_metric("inner_delivered_y"),
        retention=retain_best,
        controls=Controls(max_steps=3, eval_concurrency=2),
        inner={
            "inner": InnerLayer(
                inner_layer(),
                # 子层 Y 授权给外层的受信任 Evaluator；外层 Method 只能看到外层 X
                NestingPolicy(
                    observe=frozenset({"status", "retained", "y", "cost"}),
                    mutate=frozenset({"params"}),
                    # 每个子层各自的上限。评估一个外层候选要跑一整个内层改进过程，
                    # 成本是 外层候选数 × 外层步数 × 内层成本，所以边上要设硬限制：
                    # 超限只取消越界的那个子层，不会拖垮整个实验。
                    # 真实实验里这里通常是 cost_usd。
                    budget=Budget({"evaluations": Limit(40, "hard")}),
                ),
            )
        },
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    result = asyncio.run(Experiment(args.out).run(definitions()))
    names = {c.id: f"s{c.step}:{c.name}" for c in result.candidates}  # names repeat across steps
    print("outer X (train tasks):", {names[k]: v for k, v in result.objective_x.items()})
    print("outer Y* (held-out tasks):", {names[k]: v for k, v in result.objective_y.items()})
    print("retained:", [names[r] for r in result.retained])


if __name__ == "__main__":
    main()
