"""Run a score-blind Harness^2 task stream per WorkBuddy category."""

from __future__ import annotations

import argparse
import asyncio
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from recurva import Experiment, LayerDefinition, OpenAIProvider

from . import splits
from .agent import SHUTDOWN
from .llm import LLMError, configured_model, endpoint_prefix, load_dotenv
from .recipe import Config, checked_plan, definitions, dump, summary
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
        with (out / "run.log").open("a") as log:
            procs.append((category, subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)))
        print(f"started {category}: pid {procs[-1][1].pid}, log {out / 'run.log'}", flush=True)

    def forward(signum: int, _frame: object) -> None:
        for _, p in procs:
            if p.poll() is None:
                p.send_signal(signum)

    signal.signal(signal.SIGINT, forward)
    signal.signal(signal.SIGTERM, forward)
    failed = False
    for category, p in procs:
        code = p.wait()
        print(f"{category}: exit {code}", flush=True)
        failed |= code != 0
    if failed:
        raise SystemExit(1)


def main(
    make_definitions: Callable[[Config, list[str]], LayerDefinition] = definitions,
    launcher: Sequence[str] = ("-m", "examples.harness2.run"),
    argv: Sequence[str] | None = None,
) -> None:
    """``make_definitions`` builds the layer tree (variants override it); ``launcher``
    is how ``--category all`` starts one process per category."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, required=True)
    source = ap.add_mutually_exclusive_group(required=True)
    source.add_argument("--tasks", help="explicit task ids (one category)")
    source.add_argument(
        "--category", choices=(*splits.QUOTAS, "all"), help="one process per category"
    )
    ap.add_argument("--split", choices=splits.SPLITS, default="stream")
    ap.add_argument("--k", type=int, default=1)
    ap.add_argument("--width", type=int, default=2)
    ap.add_argument("--docker-slots", type=int, default=32)
    ap.add_argument("--model-concurrency", type=int, default=32)
    ap.add_argument("--resume", action="store_true", help="continue an interrupted experiment")
    args = ap.parse_args(argv)
    if min(args.k, args.width, args.docker_slots, args.model_concurrency) < 1:
        ap.error("k, width and concurrency limits must be positive")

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
    if args.tasks is not None:
        tasks = [t.strip() for t in args.tasks.split(",")]
        if not all(tasks) or len(set(tasks)) != len(tasks):
            ap.error("--tasks requires distinct, nonempty task ids")
    else:
        tasks = list(splits.load()["by_category"][args.category][args.split])

    load_dotenv(".env")
    cfg = Config(out=args.out, k=args.k, width=args.width, docker_slots=args.docker_slots)
    try:
        model_id = configured_model()
    except LLMError as exc:
        ap.error(str(exc))
    model = OpenAIProvider.from_env(
        model_id,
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
    try:
        layer = checked_plan(exp, make_definitions(cfg, tasks), model=model_id, resume=args.resume)
    except ValueError as exc:
        ap.error(str(exc))
    # On SIGINT/SIGTERM: stop threaded agent sessions and this process's containers first.
    exp.on_shutdown(SHUTDOWN.set)
    exp.on_shutdown(cleanup_containers)
    started = time.monotonic()
    try:
        result = asyncio.run(exp.run(layer, resume=args.resume))
    finally:
        cleanup_containers()
    rows = summary(result, exp.store.events())
    status = result.status
    if status == "completed" and (
        set(rows) != set(tasks) or any(row["status"] != "completed" for row in rows.values())
    ):
        status = "incomplete"
    report = {
        "status": status,
        "tasks_in_order": tasks,
        "wall_s": round(time.monotonic() - started, 1),
        "cost": dict(result.cost),
        "tasks": rows,
    }
    (args.out / "summary.json").write_text(dump(report), encoding="utf-8")
    print(dump(report))
    if status != "completed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
