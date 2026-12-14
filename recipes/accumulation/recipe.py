"""累积：外层沿着任务流积累经验（library），内层在每个实例上做测试时适配。

    .venv/bin/python -m recipes.accumulation.recipe --out /tmp/acc

这是 Harness² 外层的骨架。外层没有 Y：它不比较候选，也不证明 library 让内层
变得更好，所以外层的输出属于 unverified。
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
    InnerLayer,
    LayerDefinition,
    MethodBase,
    NestingPolicy,
    primary_metric,
    retain_none,
)

# 替换：真实任务流（同一领域的一串 benchmark case），按顺序处理
STREAM = {
    "t1": [5, 1, 4, 2, 3],
    "t2": [9, 3, 7, 1, 8, 2, 6, 4, 5, 0],
    "t3": [6, 5, 4, 3, 2, 1, 0],
}


def bubble(values: list[int], passes: int) -> list[int]:
    out = list(values)
    for _ in range(passes):
        for i in range(len(out) - 1):
            if out[i] > out[i + 1]:
                out[i], out[i + 1] = out[i + 1], out[i]
    return out


def inversions(values: list[int]) -> int:
    return sum(a > b for i, a in enumerate(values) for b in values[i + 1 :])


# ---------------------------------------------------------------------------
# 内层：单实例的测试时适配，读取 library 作为参考


class Solve:
    async def execute(self, cand, ctx):
        instance = STREAM[ctx.params["task"]]
        passes = int(ctx.read_json(cand.targets["strategy"])["passes"])
        out = bubble(instance, passes)
        grade = sum(a == b for a, b in zip(out, sorted(instance), strict=True)) / len(instance)
        return {"output": out, "grade": grade}


class Evidence:
    async def evaluate(self, cand, ctx):
        ex = await ctx.execution()
        return EvaluationRecord(metrics={"delivered": 1.0}, diagnostics={"output": ex["output"]})


class Grade:
    async def evaluate(self, cand, ctx):
        ex = await ctx.execution()
        return EvaluationRecord(metrics={"grade": ex["grade"]})


class AdaptWithLibrary(MethodBase):
    """Step 1：参考 library 选起点；Step 2：变体；Step 3：采纳并写出经验。"""

    async def step(self, ctx):
        instance = STREAM[ctx.params["task"]]
        library = ctx.read_json(ctx.targets.base("library"))
        cands = {c.id: c for c in ctx.candidates()}
        views = {v.candidate_id: v for v in ctx.feedback.views()}

        def passes(cid: str) -> int:
            return int(ctx.read_json(cands[cid].targets["strategy"])["passes"])

        if ctx.step == 1:
            # 参考材料，不是答案：经验说"轮数 ≈ 长度 - 1"，就从那里开始
            hint = next((les["passes_per_item"] for les in library["lessons"]), None)
            start = max(1, round(hint * len(instance))) if hint else 1
            return Commit([Candidate({"strategy": ctx.put_json({"passes": start})}, name="base")])
        if ctx.step == 2:
            base = passes(next(iter(cands)))
            return Commit(
                [
                    Candidate({"strategy": ctx.put_json({"passes": n})}, name=role)
                    for role, n in (("plus1", base + 1), ("double", base * 2))
                ]
            )
        adopted = min(
            views,
            key=lambda c: (
                inversions(views[c].payload["evidence"]["diagnostics"]["output"]),
                passes(c),
            ),
        )
        n = passes(adopted)
        ctx.outputs.update(
            {
                "adopted": cands[adopted].name,
                # 反思：从证据里提炼一条可迁移的经验（Harness² 的 EXPERIENCE.md）
                "lesson": {
                    "cue": "sorting by adjacent swaps",
                    "passes_per_item": round(n / len(instance), 3),
                },
            }
        )
        return Commit([], stop=True, summary={"adopted": cands[adopted].name})


def task_layer() -> LayerDefinition:
    return LayerDefinition(
        name="task",
        targets={"strategy": {"passes": 1}, "library": {"lessons": []}},
        method=AdaptWithLibrary,
        execute=Solve(),
        x={"evidence": Evidence()},
        y={"grade": Grade()},  # 内层 Y：同一实例的评分，封存
        objective_y=primary_metric("grade"),
        retention=retain_none,
        controls=Controls(max_steps=3),
        mutation_boundary={"library": lambda base, new: None if base == new else "read-only"},
    )


# ---------------------------------------------------------------------------
# 外层：沿任务流积累 library，没有 Y


class Episode:
    """外层的受信任 Evaluator：用这个 library 在下一个任务上跑一次内层。"""

    async def evaluate(self, cand, ctx):
        task = cand.metadata["task"]
        child = await ctx.children.run(
            "task", targets={"library": cand.targets["library"]}, params={"task": task}, label=task
        )
        out = child["outputs"]
        return EvaluationRecord(
            metrics={"lessons_written": 1.0 if out.get("lesson") else 0.0},
            diagnostics={"task": task, "adopted": out["adopted"], "lesson": out.get("lesson")},
        )


class Accumulate(MethodBase):
    """外层 Method：把每个已完成任务的经验并入 library，再为下一个任务提交。"""

    async def step(self, ctx):
        library = dict(ctx.read_json(ctx.targets.base("library")))
        lessons = list(library["lessons"])
        for v in ctx.feedback.views():
            lesson = v.payload["episode"]["diagnostics"].get("lesson")
            if lesson:
                lessons.append(lesson)
        task = list(STREAM)[ctx.step - 1]
        ctx.metric("library/lessons", len(lessons))  # DIY 指标：library 的规模
        snap = ctx.put_json({"lessons": lessons})
        ctx.outputs["library"] = snap
        # 名字保持为 "library"（每步唯一的候选，也是 main），任务 id 放 metadata
        return Commit([Candidate({"library": snap}, name="library", metadata={"task": task})])


def definitions() -> LayerDefinition:
    return LayerDefinition(
        name="stream",
        goal="Accumulate reusable lessons over a task stream.",
        targets={"library": {"lessons": []}},
        method=Accumulate,
        x={"episode": Episode()},
        # 没有 y：外层的输出属于 unverified
        controls=Controls(max_steps=len(STREAM), eval_concurrency=1),
        inner={
            "task": InnerLayer(
                task_layer(),
                # 外层只看内层的产出和成本，看不到内层的 Y
                NestingPolicy(observe=frozenset({"status", "outputs", "cost"})),
            )
        },
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    result = asyncio.run(Experiment(args.out).run(definitions()))
    for cid, recs in result.x.items():
        d = recs["episode"].diagnostics
        print(cid, d["task"], "adopted", d["adopted"], "lesson", d["lesson"])


if __name__ == "__main__":
    main()
