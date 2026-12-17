"""P2 (on top of P1): the outer layer admits a lesson only if the inner Y says it helped.

The edge policy grants the outer layer the inner run's sealed Y (``observe`` gains
"y", a parent may consume child metrics as Method input). The outer
trusted evaluator compares the adopted harness with the best baseline on the
held-out (val) Y, requiring complete scores and a strict gain. The inner Method still
never sees its own Y, and later inner runs get the filtered library without the
reason ("retention result, not retention provenance").
"""

from __future__ import annotations

import dataclasses
from typing import Any

from examples.harness2.recipe import Config, Episode
from recurva import EvaluationRecord, LayerDefinition

from . import p1


def admission(child: Any, outputs: dict[str, Any], suite: str = p1.VAL_SUITE) -> dict[str, Any]:
    """Compare adopted vs base on the inner Y of ``suite``; admit only a strict gain."""
    y = child["y"] or {}
    labels = outputs.get("labels") or {}
    adopted = outputs.get("adopted")
    bases = [
        y.get(cid, {}).get(suite, {}) for cid, lb in labels.items() if str(lb).startswith("base")
    ]
    candidate = y.get(adopted, {}).get(suite, {})
    ya = candidate.get("reward")
    count = candidate.get("tasks")
    yb = None
    if (
        count
        and bases
        and all(
            b.get("reward") is not None and b.get("graded") == b.get("tasks") == count
            for b in bases
        )
    ):
        yb = max(b["reward"] for b in bases)
    if not candidate or not bases or not all(bases):
        reason = "no_y"
    elif ya is None or yb is None or candidate.get("graded") != count:
        reason = "incomplete"
    else:
        reason = "gain" if ya > yb else "no_gain"
    return {
        "admit": reason == "gain",
        "reason": reason,
        "y_adopted": ya,
        "y_base": yb,
    }


class GatedEpisode(Episode):
    """Episode whose library entry is dropped unless the adopted harness beat base on Y."""

    async def evaluate(self, cand, ctx):
        task_id = cand.metadata["task_id"]
        child = await ctx.children.run(
            "task",
            targets={"library": cand.targets["library"]},
            params={"task_id": task_id},
            label=task_id,
        )
        if child["status"] not in ("completed", "stopped"):
            raise RuntimeError(f"inner run {child.run_id} {child['status']}: {child['error']}")
        out = child["outputs"]
        gate = admission(child, out)
        entry = out["library_entry"] if gate["admit"] else None
        return EvaluationRecord(
            metrics={
                "adopted_is_aggregate": float(str(out["adopted_label"]).startswith("agg")),
                "lesson_admitted": float(bool(entry)),
            },
            diagnostics={
                "task_id": task_id,
                "child": child.run_id,
                "adopted_label": out["adopted_label"],
                "adopted_harness": out["adopted_harness"].to_json(),
                "library_entry": entry,
                "rejected_entry": None if gate["admit"] else out["library_entry"],
                "gate": gate,
                "why": out.get("why", ""),
            },
        )


def make_definitions(cfg: Config, tasks: list[str]) -> LayerDefinition:
    outer = p1.make_definitions(cfg, tasks)
    il = outer.inner["task"]
    policy = dataclasses.replace(il.policy, observe=il.policy.observe | {"y"})
    return dataclasses.replace(
        outer,
        params={**outer.params, "variant": "P2"},
        x={"episode": GatedEpisode()},
        inner={"task": dataclasses.replace(il, policy=policy)},
    )


__all__ = ["GatedEpisode", "admission", "make_definitions"]
