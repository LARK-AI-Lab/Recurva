"""Evaluate the seed harness without adapting it between Office tasks."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import time
from pathlib import Path

from . import harness as H
from . import workbuddy as wb
from .llm import ChatClient, load_dotenv
from .rollout import execute

DEFAULT_TASKS = (
    "health-quote-L2-003,drug-inventory-split-L2-006,"
    "ticket-weekly-L3-010,procurement-reconcile-L3-015"
)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--tasks", default=DEFAULT_TASKS)
    ap.add_argument("--attempts", type=int, default=1)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--max-turns", type=int, default=80)
    args = ap.parse_args()
    if min(args.attempts, args.concurrency, args.max_turns) < 1:
        ap.error("attempts, concurrency and max-turns must be positive")
    tasks = [t.strip() for t in args.tasks.split(",")]
    if not all(tasks) or len(set(tasks)) != len(tasks):
        ap.error("--tasks requires distinct, nonempty task ids")
    load_dotenv(".env")
    client = ChatClient.from_env()
    judge = ChatClient.from_env()
    jobs = [(t, a) for t in tasks for a in range(1, args.attempts + 1)]
    started = time.monotonic()

    def one(job: tuple[str, int]) -> dict:
        tid, a = job
        task = wb.load_task(tid)
        ro = execute(
            task,
            dict(H.SEED),
            label=f"base{a}",
            run_dir=args.out / tid / f"base{a}",
            client=client,
            judge=judge,
            max_turns=args.max_turns,
        )
        s = ro.summary()
        row = {
            k: s[k] for k in ("task_id", "label", "reward", "turns", "duration_s", "stop_reason")
        }
        row["grade_status"] = ro.grade.status if ro.grade else "missing"
        print(json.dumps(row), flush=True)
        return row

    with concurrent.futures.ThreadPoolExecutor(args.concurrency) as pool:
        results = list(pool.map(one, jobs))
    rewards = [r["reward"] for r in results if r["reward"] is not None]
    complete = len(rewards) == len(results)
    report = {
        "status": "completed" if complete else "incomplete",
        "n": len(results),
        "graded": len(rewards),
        "mean_reward": sum(rewards) / len(rewards) if complete else None,
        "wall_s": round(time.monotonic() - started, 1),
        "executor_usage": client.total.__dict__,
        "judge_usage": judge.total.__dict__,
        "results": results,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not complete:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
