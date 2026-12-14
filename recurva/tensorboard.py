"""Curves in TensorBoard, exported from an experiment's event log.

    python -m recurva.tensorboard <experiment-dir> [--logdir DIR] [--follow]
    tensorboard --logdir <experiment-dir>/tensorboard

The event log stays the single source of truth; this module only renders it
(requires the ``tensorboard`` extra: ``pip install recurva[tensorboard]``).
With ``--follow`` it keeps appending while the experiment runs.

Layout. ``L`` is the layer's nesting level: 0 for the innermost layer, larger
for outer layers. Each LayerRun is one TensorBoard run at ``layer_L/<run>``,
and every tag starts with ``layer_L/`` so the UI groups curves by layer and
runs of the same layer share tags (overlay them to compare)::

    layer_L/metrics_x/<suite>/<metric>/<candidate>   Metrics X, one curve per candidate name
    layer_L/metrics_x/<suite>/<metric>/main          ... of the step's main candidate
    layer_L/metrics_y/<suite>/<metric>/<candidate>   Metrics Y (sealed; developer view)
    layer_L/metrics_y/<suite>/<metric>/main
    layer_L/objective_x/<candidate>, .../main        the layer's objectives
    layer_L/objective_y/<candidate>, .../main
    layer_L/basics/step_seconds                      duration of each Method step
    layer_L/basics/candidates                        candidates committed in the step
    layer_L/basics/<dim>                             usage attributed to the step: input_tokens,
                                                     output_tokens, cost_usd, model_calls,
                                                     child_runs (inner runs triggered), evaluations
    layer_L/usage_cumulative/<dim>                   running totals while the run is live
    layer_L/custom/<name>                            ctx.metric(...) from Methods and X evaluators
    layer_L/custom_sealed/<name>                     ctx.metric(...) from Y evaluators

The x axis is the step everywhere. Candidate names should be stable across
steps (roles such as "inv1"), so each forms one curve; the main candidate
(single-candidate commits, or ``Candidate(main=True)``) is also written as
"main". A run summary (status, steps, retained, error) is written as text.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

STEP_DIMS = (
    "input_tokens",
    "output_tokens",
    "cost_usd",
    "model_calls",
    "child_runs",
    "evaluations",
)
LIVE_DIMS = ("input_tokens", "output_tokens", "cost_usd", "model_calls")


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.=-]+", "_", name)[:80]


@dataclass
class _RunState:
    run_id: str
    layer: str
    label: str
    level: int = 0
    writer: Any = None
    cands: dict[str, tuple[str, int, bool]] = field(default_factory=dict)  # id -> name, step, main
    step_started: dict[int, float] = field(default_factory=dict)
    step_usage: dict[int, dict[str, float]] = field(default_factory=lambda: defaultdict(dict))
    cumulative: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    current_step: int = 0


class Exporter:
    """Incrementally renders ``events.jsonl`` into TensorBoard event files."""

    def __init__(self, experiment: str | Path, logdir: str | Path | None = None) -> None:
        try:
            from tensorboardX import SummaryWriter
        except ImportError as exc:  # pragma: no cover - depends on the optional extra
            raise ImportError(
                "TensorBoard export needs the optional extra: pip install 'recurva[tensorboard]'"
            ) from exc
        self._writer_cls = SummaryWriter
        self.events_path = Path(experiment) / "events.jsonl"
        self.logdir = Path(logdir) if logdir else Path(experiment) / "tensorboard"
        self._offset = 0
        self._partial = b""
        self.runs: dict[str, _RunState] = {}
        self.finished = False

    def reset(self) -> None:
        """Start from an empty logdir (an export is always rebuilt from the log)."""
        if self.logdir.exists():
            shutil.rmtree(self.logdir)
        self.logdir.mkdir(parents=True)

    # -- reading -----------------------------------------------------------------

    def poll(self) -> int:
        """Render every complete event appended since the last poll."""
        if not self.events_path.exists():
            return 0
        with self.events_path.open("rb") as fh:
            fh.seek(self._offset)
            chunk = fh.read()
        self._offset += len(chunk)
        data = self._partial + chunk
        lines = data.split(b"\n")
        self._partial = lines.pop()  # incomplete last line (if any)
        n = 0
        for line in lines:
            if line.strip():
                self._handle(json.loads(line))
                n += 1
        for st in self.runs.values():
            if st.writer is not None:
                st.writer.flush()
        return n

    def close(self) -> None:
        for st in self.runs.values():
            if st.writer is not None:
                st.writer.close()

    # -- rendering ---------------------------------------------------------------

    def _writer(self, st: _RunState) -> Any:
        if st.writer is None:
            name = st.run_id + (f"_{_safe(st.label)}" if st.label else "")
            st.writer = self._writer_cls(logdir=str(self.logdir / f"layer_{st.level}" / name))
        return st.writer

    def _scalar(self, st: _RunState, tag: str, value: float, step: int, t: float) -> None:
        tag = f"layer_{st.level}/{tag}"
        self._writer(st).add_scalar(tag, float(value), int(step), walltime=t)

    def _candidate(self, st: _RunState, group: str, cid: str, value: float, t: float) -> None:
        """One point on the candidate's own curve, and on "main" if it is the main one."""
        name, step, main = st.cands.get(cid, (cid.rsplit("/", 1)[-1], 0, False))
        self._scalar(st, f"{group}/{_safe(name)}", value, step, t)
        if main:
            self._scalar(st, f"{group}/main", value, step, t)

    def _handle(self, ev: dict[str, Any]) -> None:
        kind, t = ev.get("type"), float(ev.get("t", time.time()))
        if kind == "experiment.finished":
            # An interrupted run finishes and is resumed later: keep following it.
            self.finished = not ev.get("interrupted")
            return
        if kind in ("experiment.started", "experiment.resumed"):
            self.finished = False
            return
        rid = str(ev.get("run") or "")
        if kind == "run.started":
            self.runs[rid] = _RunState(
                rid, ev.get("layer", "layer"), ev.get("label", ""), int(ev.get("level", 0))
            )
            return
        st = self.runs.get(rid) if rid else None
        if st is None:
            return
        if kind == "step.started":
            st.current_step = int(ev["step"])
            st.step_started[st.current_step] = t
        elif kind == "commit":
            c = ev["candidate"]
            st.cands[c["id"]] = (c.get("name") or c["id"], int(ev["step"]), bool(c.get("main")))
        elif kind == "step.finished":
            step = int(ev["step"])
            if step in st.step_started:
                self._scalar(st, "basics/step_seconds", t - st.step_started[step], step, t)
            self._scalar(st, "basics/candidates", len(ev.get("candidates", [])), step, t)
        elif kind == "eval.finished":
            group = "metrics_x" if ev.get("role") == "x" else "metrics_y"
            for name, value in ev["record"].get("metrics", {}).items():
                self._candidate(st, f"{group}/{ev['suite']}/{name}", ev["candidate"], value, t)
        elif kind == "metric":
            group = "custom_sealed" if ev.get("sealed") else "custom"
            step = int(ev.get("step", st.current_step) or 0)
            self._scalar(st, f"{group}/{ev['name']}", ev["value"], step, t)
        elif kind == "usage":
            raw_step = ev.get("step")
            step = int(raw_step) if raw_step is not None else st.current_step
            bucket = st.step_usage[step]
            for dim, value in ev.get("amounts", {}).items():
                bucket[dim] = bucket.get(dim, 0.0) + float(value)
                st.cumulative[dim] += float(value)
                if dim in LIVE_DIMS:
                    self._scalar(st, f"usage_cumulative/{dim}", st.cumulative[dim], step, t)
        elif kind == "run.finished":
            for step in sorted(st.step_usage):
                if step <= 0:
                    continue
                for dim in STEP_DIMS:
                    self._scalar(st, f"basics/{dim}", st.step_usage[step].get(dim, 0.0), step, t)
            for axis in ("x", "y"):
                for cid, value in (ev.get(f"objective_{axis}") or {}).items():
                    if isinstance(value, (int, float)) and cid in st.cands:
                        self._candidate(st, f"objective_{axis}", cid, value, t)
            summary = {
                k: ev.get(k) for k in ("status", "steps", "retained", "error", "interrupted")
            }
            self._writer(st).add_text(
                f"layer_{st.level}/run_summary", f"`{json.dumps(summary)}`", 0, walltime=t
            )


def export(
    experiment: str | Path,
    logdir: str | Path | None = None,
    *,
    follow: bool = False,
    interval: float = 10.0,
) -> Path:
    exporter = Exporter(experiment, logdir)
    exporter.reset()
    try:
        exporter.poll()
        while follow and not exporter.finished:
            time.sleep(interval)
            exporter.poll()
    finally:
        exporter.close()
    return exporter.logdir


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("experiment", type=Path)
    ap.add_argument("--logdir", type=Path, help="default: <experiment>/tensorboard")
    ap.add_argument(
        "--follow", action="store_true", help="keep appending until the experiment ends"
    )
    ap.add_argument("--interval", type=float, default=10.0, help="seconds between polls (--follow)")
    args = ap.parse_args()
    try:
        logdir = export(args.experiment, args.logdir, follow=args.follow, interval=args.interval)
    except KeyboardInterrupt:
        logdir = args.logdir or args.experiment / "tensorboard"
    print(f"wrote {logdir}\nview: tensorboard --logdir {logdir}")


if __name__ == "__main__":
    main()
