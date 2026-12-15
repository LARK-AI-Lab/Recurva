"""Generate and verify paired Base/H2 specs for the 100 Harvey test tasks by area."""

import argparse
import copy
import json
from pathlib import Path

from examples.harvey.online.planner import StreamConfig, digest
from examples.harvey.paths import task_data_root
from examples.harvey.team_experiment import actor_tasks


def build_specs(
    project: Path,
    template_spec: Path,
    output_dir: Path,
    *,
    seed: int = 42,
    solver_model: str = "DeepSeek-V4.1-Flash-1017",
    improver_model: str = "GLM-5.3",
    judge_model: str = "Kimi-K3",
):
    project = project.resolve()
    orders_file = project / "downstreams/tasks/docs/harvey-harness2/stream-orders.json"
    orders_data = json.loads(orders_file.read_text())
    matches = [o for o in orders_data["orders"] if o.get("seed") == seed]
    if len(matches) != 1:
        raise ValueError(f"Expected unique order for seed={seed}")
    by_area = matches[0]["within_domain_order"]
    template = json.loads(template_spec.read_text())
    data_root = task_data_root(project)
    lock_file = project / "downstreams/tasks/docs/harvey-harness2/split.lock.json"

    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = {"seed": seed, "split": "test", "areas": {}, "total_tasks": 0}
    for area in sorted(by_area):
        task_ids = list(by_area[area])
        area_dir = output_dir / area
        area_dir.mkdir(parents=True, exist_ok=True)
        for arm in ("base", "h2-rear-k1"):
            spec = copy.deepcopy(template)
            spec["split"] = "test"
            spec["backend"]["solver_model"] = solver_model
            spec["backend"]["improver_model"] = improver_model
            spec["backend"]["judge_model"] = judge_model
            spec["stream"]["arm"] = arm
            spec["stream"]["task_ids"] = task_ids
            spec["stream"]["order_digest"] = digest(task_ids)
            stream = StreamConfig(**{**spec["stream"], "task_ids": tuple(task_ids)})
            if arm == "base":
                loaded = actor_tasks(stream, data_root, lock_file, "test")
                if len(loaded) != len(task_ids):
                    raise ValueError(f"Task verification mismatch for {area}")
            (area_dir / f"{area}-{arm}.spec.json").write_text(
                json.dumps(spec, ensure_ascii=False, indent=2)
            )
        manifest["areas"][area] = len(task_ids)
        manifest["total_tasks"] += len(task_ids)
    if manifest["total_tasks"] != 100:
        raise ValueError(f"Expected 100 Harvey test tasks, got {manifest['total_tasks']}")
    (output_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    return manifest


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project", type=Path, required=True)
    p.add_argument("--template", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--solver-model", default="DeepSeek-V4.1-Flash-1017")
    p.add_argument("--improver-model", default="GLM-5.3")
    p.add_argument("--judge-model", default="Kimi-K3")
    args = p.parse_args()
    manifest = build_specs(
        args.project,
        args.template,
        args.output,
        seed=args.seed,
        solver_model=args.solver_model,
        improver_model=args.improver_model,
        judge_model=args.judge_model,
    )
    print(json.dumps(manifest, ensure_ascii=False))


if __name__ == "__main__":
    main()
