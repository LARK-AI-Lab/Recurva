"""SIGTERM on a real process: shutdown hooks stop thread work, the log records the
interruption, the process exits promptly, and the experiment resumes."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name == "nt", reason="requires POSIX SIGTERM handlers")

SCRIPT = textwrap.dedent(
    """
    import asyncio, sys, threading, time
    from recurva import (Candidate, Commit, Controls, EvaluationRecord, Experiment,
                                LayerDefinition, MethodBase, primary_metric)

    STOP = threading.Event()

    def blocking_work(seconds):
        # stands in for a docker rollout / agent session running in a worker thread
        end = time.monotonic() + seconds
        while time.monotonic() < end and not STOP.is_set():
            time.sleep(0.05)

    class M(MethodBase):
        async def step(self, ctx):
            return Commit([Candidate({"v": ctx.put_json(ctx.step)})])

    class Slow:
        async def evaluate(self, cand, ctx):
            v = ctx.read_json(cand.targets["v"])
            if v == 2 and sys.argv[2] == "first":
                print("READY", flush=True)
                await asyncio.to_thread(blocking_work, 600)
            return EvaluationRecord(metrics={"s": float(v)})

    layer = LayerDefinition(name="sig", targets={"v": 0}, method=M, x={"x": Slow()},
                            y={"y": Slow()}, objective_y=primary_metric("s"),
                            controls=Controls(max_steps=3))
    exp = Experiment(sys.argv[1])
    exp.on_shutdown(STOP.set)
    r = asyncio.run(exp.run(layer, resume=sys.argv[2] == "resume"))
    print("STATUS", r.status, len(r.candidates), flush=True)
    """
)


def test_sigterm_interrupts_and_resume_completes(tmp_path: Path):
    script = tmp_path / "exp.py"
    script.write_text(SCRIPT)
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    store = tmp_path / "store"
    proc = subprocess.Popen(
        [sys.executable, str(script), str(store), "first"],
        stdout=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert proc.stdout is not None
    assert proc.stdout.readline().strip() == "READY"
    started = time.monotonic()
    proc.send_signal(signal.SIGTERM)
    out, _ = proc.communicate(timeout=60)
    assert time.monotonic() - started < 30, "shutdown waited for thread work"
    assert "STATUS cancelled" in out
    events = [json.loads(ln) for ln in (store / "events.jsonl").read_text().splitlines()]
    assert any(e["type"] == "experiment.interrupted" for e in events)
    assert any(e["type"] == "run.finished" and e.get("interrupted") for e in events)

    done = subprocess.run(
        [sys.executable, str(script), str(store), "resume"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert "STATUS completed 3" in done.stdout, done.stderr


async def test_host_signal_handler_survives_experiment(tmp_path):
    from recurva import Commit, Experiment, LayerDefinition, MethodBase

    class Done(MethodBase):
        async def step(self, ctx):
            return Commit([])

    def host_handler(signum, frame):
        pass

    old = signal.signal(signal.SIGTERM, host_handler)
    try:
        await Experiment(tmp_path).run(LayerDefinition("signal", {}, Done))
        assert signal.getsignal(signal.SIGTERM) is host_handler
    finally:
        signal.signal(signal.SIGTERM, old)
