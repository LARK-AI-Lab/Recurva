"""P1: the inner Y is measured on held-out (val) tasks instead of the same task.

Only the measurement changes. The Method still sees no score of any kind, and
adoption stays blind (upstream selection). The same-task reward is kept as a
second, sealed Y suite (``workbuddy``) so it stays comparable with the control.
"""

from __future__ import annotations

import asyncio
import dataclasses

from examples.harness2 import splits
from examples.harness2.recipe import Config, _charge_after, definitions
from recurva import EvaluationRecord, LayerDefinition, primary_metric

VAL_SUITE = "val"


class HeldOutY:
    """Y: the candidate harness rolled out and graded on every val task of its category."""

    def __init__(self, cfg: Config, split: str = "val") -> None:
        self.cfg, self.split = cfg, split
        self._slots: asyncio.Semaphore | None = None

    async def evaluate(self, cand, ctx):
        if self._slots is None:
            self._slots = asyncio.Semaphore(self.cfg.docker_slots)
        category = self.cfg.hooks.load_task(ctx.params["task_id"]).category
        tasks = list(splits.load()["by_category"][category][self.split])
        tree = ctx.read_tree_text(cand.targets["harness"])

        async def one(task_id: str) -> tuple[str, float | None]:
            # Everything on the Y side is sealed: the Method never learns its cost either.
            executor = self.cfg.hooks.client(ctx, sealed=True)
            judge = self.cfg.hooks.client(ctx, sealed=True)
            async with self._slots:  # type: ignore[union-attr]
                ro = await asyncio.to_thread(
                    self.cfg.hooks.execute,
                    self.cfg.hooks.load_task(task_id),
                    tree,
                    label=f"{cand.name}@{task_id}",
                    run_dir=self.cfg.out / "rollouts_val" / cand.run_id / cand.name / task_id,
                    client=executor,
                    judge=judge,
                )
            _charge_after(ctx, executor, "executor_val", sealed=True)
            _charge_after(ctx, judge, "judge_val", sealed=True)
            return task_id, (ro.grade.reward if ro.grade else None)

        results = dict(await asyncio.gather(*(one(t) for t in tasks)))
        scored = [v for v in results.values() if v is not None]
        if not scored:
            raise RuntimeError(f"no val task could be graded ({len(tasks)} tasks)")
        return EvaluationRecord(
            metrics={
                "reward": sum(scored) / len(scored),
                "graded": float(len(scored)),
                "tasks": float(len(results)),
            },
            cases=[{"task": t, "reward": r} for t, r in results.items()],
        )


def make_definitions(cfg: Config, tasks: list[str]) -> LayerDefinition:
    outer = definitions(cfg, tasks)
    il = outer.inner["task"]
    inner = dataclasses.replace(
        il.definition,
        y={**il.definition.y, VAL_SUITE: HeldOutY(cfg)},
        objective_y=primary_metric("reward", suite=VAL_SUITE),
        controls=dataclasses.replace(
            il.definition.controls,
            eval_concurrency=max(4, il.definition.controls.eval_concurrency * 2),
        ),
    )
    return dataclasses.replace(outer, inner={"task": dataclasses.replace(il, definition=inner)})


__all__ = ["HeldOutY", "VAL_SUITE", "make_definitions"]
