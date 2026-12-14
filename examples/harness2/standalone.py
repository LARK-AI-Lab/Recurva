"""P1: Harness^2 without Recurva (reference behaviour and timing baseline).

    .venv/bin/python -m examples.harness2.standalone \
        --out runs/p1 --tasks ticket-weekly-L3-010 --k 1

Tasks run as a stream (one domain library, oldest first), like
``harness2.core.schedule.run_domain``.  Sealed grades are written to
``report.json`` only; they never enter any decision context.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from . import harness as H
from . import workbuddy as wb
from .llm import ChatClient, load_dotenv
from .recursion import Library, Runtime, cleanup_containers, run_task
from .rollout import execute


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--tasks", required=True)
    ap.add_argument("--k", type=int, default=1)
    ap.add_argument("--width", type=int, default=2)
    args = ap.parse_args()
    load_dotenv(".env")
    executor = ChatClient.from_env()
    improver = ChatClient.from_env()
    judge = ChatClient.from_env()
    args.out.mkdir(parents=True, exist_ok=True)
    log_path = args.out / "events.log"

    def log(msg: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        print(line, flush=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def rollout(task: wb.Task, tree: H.Tree, label: str):
        return execute(
            task,
            tree,
            label=label,
            run_dir=args.out / task.task_id / "runs" / label,
            client=executor,
            judge=judge,
        )

    rt = Runtime(client=improver, rollout=rollout, work_dir=args.out, width=args.width, log=log)
    report: dict = {"tasks": {}}
    started = time.monotonic()
    try:
        for tid in args.tasks.split(","):
            task = wb.load_task(tid)
            library = Library(args.out / "library" / task.category, task.category)
            res = run_task(rt, task, dict(H.SEED), library, k=args.k)
            report["tasks"][tid] = {
                "adopted": res.adopted_label,
                "selection": {k: v for k, v in res.selection.items() if k != "why"},
                "sealed_grades": res.sealed_grades(),
                "library_entry": res.library_entry,
                "accepted": {k: c.accepted for k, c in res.candidates.items()},
                "duration_s": round(res.duration_s, 1),
            }
            log(f"[{tid}] adopted={res.adopted_label} grades={res.sealed_grades()}")
            H.write_dir(res.adopted_tree, args.out / tid / "adopted_harness")
            (args.out / tid / "reflection.md").write_text(res.reflection, encoding="utf-8")
    finally:
        cleanup_containers()
        report["wall_s"] = round(time.monotonic() - started, 1)
        report["usage"] = {
            "executor": executor.total.__dict__,
            "improver": improver.total.__dict__,
            "judge": judge.total.__dict__,
        }
        (args.out / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )


if __name__ == "__main__":
    main()
