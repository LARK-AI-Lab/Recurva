"""P1: the inner Y is measured on held-out (val) tasks instead of the same task.

Only the measurement changes. The Method still sees no score of any kind, and
adoption stays blind (upstream selection). The same-task reward is kept as a
second, sealed Y suite (``workbuddy``) so it stays comparable with the control.
"""

from __future__ import annotations

import asyncio
import dataclasses

from examples.harness2 import splits
from examples.harness2.recipe import Config, definitions, held_out_case
from recurva import EvaluationRecord, LayerDefinition

VAL_SUITE = "val"


class HeldOutY:
    """Y: the candidate harness rolled out and graded on every val task of its category."""

    def __init__(self, cfg: Config, split: str = "val") -> None:
        self.cfg = cfg
        self.tasks = {c: parts[split] for c, parts in splits.load()["by_category"].items()}

    async def evaluate(self, cand, ctx):
        category = self.cfg.hooks.load_task(ctx.params["task_id"]).category
        tasks = self.tasks[category]
        tree = ctx.read_tree_text(cand.targets["harness"])

        root = self.cfg.out / "rollouts_val" / cand.run_id / cand.name
        cases = await asyncio.gather(
            *(
                held_out_case(self.cfg, ctx, tree, t, label=f"{cand.name}@{t}", run_dir=root / t)
                for t in tasks
            )
        )
        scored = [c["reward"] for c in cases if c["reward"] is not None]
        metrics = {"graded": float(len(scored)), "tasks": float(len(tasks))}
        if scored and len(scored) == len(tasks):
            metrics["reward"] = sum(scored) / len(scored)
        return EvaluationRecord(metrics=metrics, cases=cases)


def make_definitions(cfg: Config, tasks: list[str]) -> LayerDefinition:
    outer = definitions(cfg, tasks)
    il = outer.inner["task"]
    validation = HeldOutY(cfg)
    inner = dataclasses.replace(
        il.definition,
        y={**il.definition.y, VAL_SUITE: validation},
        objective_y=lambda records: (
            records[VAL_SUITE].metrics.get("reward") if VAL_SUITE in records else None
        ),
        controls=dataclasses.replace(
            il.definition.controls,
            eval_concurrency=max(4, il.definition.controls.eval_concurrency * 2),
        ),
    )
    return dataclasses.replace(
        outer,
        params={
            **outer.params,
            "variant": "P1",
            "validation_tasks": validation.tasks[outer.params["domain"]],
        },
        inner={"task": dataclasses.replace(il, definition=inner)},
    )


__all__ = ["HeldOutY", "VAL_SUITE", "make_definitions"]
