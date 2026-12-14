"""P0 baseline: seed harness on a few Office tasks, no Recurva involved.

    .venv/bin/python -m examples.harness2.baseline \
        --out runs/p0-baseline --tasks a,b,c
"""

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
    load_dotenv(".env")
    client = ChatClient.from_env()
    judge = ChatClient.from_env()
    jobs = [(t, a) for t in args.tasks.split(",") for a in range(1, args.attempts + 1)]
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
        s["grade"] = ro.grade.to_json() if ro.grade else None
        print(
            json.dumps(
                {
                    k: s[k]
                    for k in ("task_id", "label", "reward", "turns", "duration_s", "stop_reason")
                }
            ),
            flush=True,
        )
        return s

    with concurrent.futures.ThreadPoolExecutor(args.concurrency) as pool:
        results = list(pool.map(one, jobs))
    rewards = [r["reward"] for r in results if r["reward"] is not None]
    report = {
        "n": len(results),
        "mean_reward": sum(rewards) / len(rewards) if rewards else None,
        "wall_s": round(time.monotonic() - started, 1),
        "executor_usage": client.total.__dict__,
        "judge_usage": judge.total.__dict__,
        "results": [
            {k: r[k] for k in ("task_id", "label", "reward", "turns", "duration_s", "stop_reason")}
            for r in results
        ],
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
