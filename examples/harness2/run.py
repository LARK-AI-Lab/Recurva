"""Run Harness^2 on recurva.

    # one task stream per category, all three in parallel (each in its own process):
    .venv/bin/python -m examples.harness2.run --out <out> --category all
    # one category's stream from splits.json:
    .venv/bin/python -m examples.harness2.run --out <out> --category doc-ops
    # explicit tasks (one category):
    .venv/bin/python -m examples.harness2.run --out <out> --tasks a,b --k 1

Then observe:

    .venv/bin/python -m recurva.report <out>/<category>/experiment
    .venv/bin/python -m recurva.tensorboard <out>/<category>/experiment --follow

and evaluate the adopted harnesses on the test split afterwards:

    .venv/bin/python -m examples.harness2.evaluate \
        --runs <out>/data-file-ops <out>/doc-ops <out>/automation-workdir --out <out>/test-eval
"""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from recurva import Experiment, LayerDefinition, OpenAIProvider

from . import splits
from .agent import SHUTDOWN
from .llm import endpoint_prefix, load_dotenv
from .recipe import Config, definitions, dump, summary
from .recursion import cleanup_containers


def run_all(args: argparse.Namespace, passthrough: list[str], launcher: list[str]) -> None:
    """One process per category; SIGINT/SIGTERM are forwarded so each shuts down cleanly."""
    procs = []
    for category in sorted(splits.QUOTAS):
        out = args.out / category
        out.mkdir(parents=True, exist_ok=True)
        cmd = [
            sys.executable,
            *launcher,
            "--out",
            str(out),
            "--category",
            category,
            "--split",
            args.split,
            *passthrough,
        ]
        log = (out / "run.log").open("a")
        procs.append((category, subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)))
        print(f"started {category}: pid {procs[-1][1].pid}, log {out / 'run.log'}", flush=True)

    def forward(signum: int, _frame: object) -> None:
        for _, p in procs:
            if p.poll() is None:
                p.send_signal(signum)

    signal.signal(signal.SIGINT, forward)
    signal.signal(signal.SIGTERM, forward)
    for category, p in procs:
        print(f"{category}: exit {p.wait()}", flush=True)


def main(
    make_definitions: Callable[[Config, list[str]], LayerDefinition] = definitions,
    launcher: Sequence[str] = ("-m", "examples.harness2.run"),
    argv: Sequence[str] | None = None,
) -> None:
    """``make_definitions`` builds the layer tree (variants override it); ``launcher``
    is how ``--category all`` starts one process per category."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--tasks", default="", help="explicit task ids (one category)")
    ap.add_argument("--category", default="", help="a category, or 'all' (one process each)")
    ap.add_argument("--split", default="stream", help="split of splits.json to stream over")
    ap.add_argument("--k", type=int, default=1)
    ap.add_argument("--width", type=int, default=2)
    ap.add_argument("--docker-slots", type=int, default=32)
    ap.add_argument("--model-concurrency", type=int, default=32)
    ap.add_argument("--resume", action="store_true", help="continue an interrupted experiment")
    args = ap.parse_args(argv)

    if args.category == "all":
        passthrough = [
            "--k",
            str(args.k),
            "--width",
            str(args.width),
            "--docker-slots",
            str(args.docker_slots),
            "--model-concurrency",
            str(args.model_concurrency),
        ]
        if args.resume:
            passthrough.append("--resume")
        run_all(args, passthrough, list(launcher))
        return
    if args.tasks:
        tasks = args.tasks.split(",")
    elif args.category:
        tasks = list(splits.load()["by_category"][args.category][args.split])
    else:
        ap.error("give --tasks, --category <name> or --category all")

    load_dotenv(".env")
    cfg = Config(out=args.out, k=args.k, width=args.width, docker_slots=args.docker_slots)
    model = OpenAIProvider.from_env(
        os.environ.get("H2_MODEL", "deepseek-v4.1-flash-1017"),
        # H2_ENDPOINT=backup uses BACKUP_LLM_BASE_URL / BACKUP_LLM_API_KEY from .env
        prefix=endpoint_prefix(),
        # Liveness limits, set generously: queueing + prefill of a long prompt may
        # take many minutes before the first byte; once streaming, 10 minutes of
        # silence counts as a hung request.
        first_byte_timeout_s=1800.0,
        idle_timeout_s=600.0,
        request_timeout_s=3600.0,
        max_concurrency=args.model_concurrency,
    )
    exp = Experiment(args.out / "experiment", models={"default": model})
    # On SIGINT/SIGTERM: stop threaded agent sessions and this process's containers first.
    exp.on_shutdown(SHUTDOWN.set)
    exp.on_shutdown(cleanup_containers)
    started = time.monotonic()
    try:
        result = asyncio.run(exp.run(make_definitions(cfg, tasks), resume=args.resume))
    finally:
        cleanup_containers()
    report = {
        "status": result.status,
        "tasks_in_order": tasks,
        "wall_s": round(time.monotonic() - started, 1),
        "cost": dict(result.cost),
        "tasks": summary(result, exp.store.events()),
    }
    (args.out / "summary.json").write_text(dump(report), encoding="utf-8")
    print(dump(report))


if __name__ == "__main__":
    main()
