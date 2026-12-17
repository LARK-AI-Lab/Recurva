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
    layer_L/usage_cumulative/<dim>                   local running totals by event sequence
    layer_L/usage_subtree_cumulative/<dim>           same, including descendants
    layer_L/custom/<name>                            ctx.metric(...) from Methods and X evaluators
    layer_L/custom_sealed/<name>                     ctx.metric(...) from Y evaluators

Except for running totals, the x axis is the step. Candidate names should be stable across
steps (roles such as "inv1"), so each forms one curve; the main candidate
(single-candidate commits, or ``Candidate(main=True)``) is also written as
"main". A run summary (status, steps, retained, error) is written as text.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

STEP_DIMS = (
    "input_tokens",
    "output_tokens",
    "cost_usd",
    "model_calls",
    "child_runs",
    "evaluations",
)
_MANIFEST = ".recurva-tensorboard.json"


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.=-]+", "_", name)[:80]


def _decode(line: bytes) -> dict[str, Any]:
    event = json.loads(line)
    if not isinstance(event, dict) or not isinstance(event.get("type"), str):
        raise ValueError("Expected a JSON event with a type")
    if event["type"] == "run.started":
        rid = str(event.get("run") or "")
        if not rid or rid in {".", ".."} or any(c in rid for c in "/\\:\0"):
            raise ValueError(f"Unsafe run identifier: {rid!r}")
    return event


def _link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _digest(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _owned_files(root: Path, source: Path) -> list[Path] | None:
    """Verify the entire export before removing anything. Never trust paths from a marker."""
    if not root.exists():
        return None
    error = ValueError(f"Use an empty logdir or an unmodified Recurva export of {source}: {root}")
    if not root.is_dir():
        raise error
    if not any(root.iterdir()):
        return None
    marker = root / _MANIFEST
    if _link(marker) or not marker.is_file() or marker.stat().st_nlink != 1:
        raise error
    data = json.loads(marker.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("source") != str(source):
        raise error
    files = data.get("files")
    if not isinstance(files, dict):
        raise error
    # Walk only the expected layer/run/file layout. Entries must match exactly,
    # including empty or unrelated directories, and links must never be followed.
    owned = []
    for layer in root.iterdir():
        if layer == marker:
            continue
        if _link(layer) or not re.fullmatch(r"layer_[0-9]+", layer.name) or not layer.is_dir():
            raise error
        if not any(layer.iterdir()):
            raise error
        for run in layer.iterdir():
            if _link(run) or not run.is_dir() or not any(run.iterdir()):
                raise error
            for path in run.iterdir():
                key = path.relative_to(root).as_posix()
                if (
                    _link(path)
                    or not path.is_file()
                    or path.stat().st_nlink != 1
                    or not re.fullmatch(
                        r"events[.]out[.]tfevents[.].+[.]recurva-[0-9a-f]{32}", path.name
                    )
                    or key not in files
                    or files[key] != _digest(path)
                ):
                    raise error
                owned.append(path)
    if len(owned) != len(files):
        raise error
    return owned


@dataclass
class _RunState:
    run_id: str
    layer: str
    label: str
    level: int = 0
    parent: _RunState | None = None
    writer: Any = None
    cands: dict[str, tuple[str, int, bool]] = field(default_factory=dict)  # id -> name, step, main
    step_started: dict[int, float] = field(default_factory=dict)
    step_usage: dict[int, dict[str, float]] = field(default_factory=lambda: defaultdict(dict))
    cumulative: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    subtree: dict[str, float] = field(default_factory=lambda: defaultdict(float))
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
        self._files: list[Path] = []
        self._ready = False
        self._sequence = 0
        self._offset = 0
        self._partial = b""
        self.runs: dict[str, _RunState] = {}
        self.finished = False

    def reset(self) -> None:
        """Rebuild only this experiment's own, unchanged event files."""
        source = self.events_path.parent.resolve()
        root = self.logdir.resolve()
        if _link(self.logdir) or source.is_relative_to(root):
            raise ValueError(f"Unsafe TensorBoard logdir: {self.logdir}")
        owned = _owned_files(root, source)
        if not self.events_path.exists():  # --follow can wait for the first event
            return
        if _link(self.events_path) or not self.events_path.is_file():
            raise ValueError(f"Expected a regular event log: {self.events_path}")
        if owned:
            # Check complete lines before touching an earlier export. The last
            # line may still be in flight when following a live experiment.
            has_events = False
            with self.events_path.open("rb") as fh:
                for line in fh:
                    if line.endswith(b"\n") and line.strip():
                        _decode(line)
                        has_events = True
            if not has_events:
                raise ValueError(f"No complete events in {self.events_path}")
            for path in owned:
                path.unlink()
            for run in {p.parent for p in owned}:
                run.rmdir()
            for layer in {p.parent.parent for p in owned}:
                layer.rmdir()
        root.mkdir(parents=True, exist_ok=True)
        if owned is not None:
            (root / _MANIFEST).unlink()
        self._ready = True

    # -- reading -----------------------------------------------------------------

    def poll(self) -> int:
        """Render every complete event appended since the last poll."""
        if not self.events_path.exists():
            return 0
        if not self._ready:
            self.reset()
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
                self._handle(_decode(line))
                n += 1
        for st in self.runs.values():
            if st.writer is not None:
                st.writer.flush()
        return n

    def close(self) -> None:
        for st in self.runs.values():
            if st.writer is not None:
                st.writer.close()
        if self._ready:
            files = {p.relative_to(self.logdir).as_posix(): _digest(p) for p in self._files}
            data = {"source": str(self.events_path.parent.resolve()), "files": files}
            with (self.logdir / _MANIFEST).open("x", encoding="utf-8") as fh:
                json.dump(data, fh)
            self._ready = False

    # -- rendering ---------------------------------------------------------------

    def _writer(self, st: _RunState) -> Any:
        if st.writer is None:
            name = st.run_id + (f"_{_safe(st.label)}" if st.label else "")
            layer = self.logdir / f"layer_{st.level}"
            if _link(layer) or _link(self.logdir):
                raise ValueError(f"Unsafe TensorBoard logdir: {layer}")
            path = layer / name
            path.mkdir(parents=True, exist_ok=False)
            suffix = f".recurva-{uuid4().hex}"
            st.writer = self._writer_cls(logdir=str(path), filename_suffix=suffix)
            (event_file,) = path.glob(f"events.out.tfevents.*{suffix}")
            self._files.append(event_file)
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
        self._sequence += 1
        kind, t = ev.get("type"), float(ev.get("t", time.time()))
        if kind == "experiment.finished":
            # An interrupted run finishes and is resumed later: keep following it.
            self.finished = not ev.get("interrupted")
            return
        if kind in ("experiment.started", "experiment.resumed"):
            self.finished = bool(ev.get("already_finished"))
            return
        rid = str(ev.get("run") or "")
        if kind == "run.started":
            self.runs[rid] = _RunState(
                rid,
                ev.get("layer", "layer"),
                ev.get("label", ""),
                int(ev.get("level", 0)),
                parent=self.runs.get(str(ev.get("parent") or "")),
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
            seq = int(ev.get("seq", self._sequence))
            for dim, value in ev.get("amounts", {}).items():
                bucket[dim] = bucket.get(dim, 0.0) + float(value)
                if dim not in STEP_DIMS:
                    continue
                st.cumulative[dim] += float(value)
                self._scalar(st, f"usage_cumulative/{dim}", st.cumulative[dim], seq, t)
                node: _RunState | None = st
                while node is not None:
                    node.subtree[dim] += float(value)
                    self._scalar(node, f"usage_subtree_cumulative/{dim}", node.subtree[dim], seq, t)
                    node = node.parent
        elif kind == "run.finished" and not ev.get("interrupted"):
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
    if not follow and not exporter.events_path.exists():
        raise FileNotFoundError(exporter.events_path)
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
    ap.add_argument(
        "--logdir",
        type=Path,
        help="empty directory or prior export of this run (default: <experiment>/tensorboard)",
    )
    ap.add_argument(
        "--follow", action="store_true", help="keep appending until the experiment ends"
    )
    ap.add_argument("--interval", type=float, default=10.0, help="seconds between polls (--follow)")
    args = ap.parse_args()
    try:
        logdir = export(args.experiment, args.logdir, follow=args.follow, interval=args.interval)
    except (OSError, ValueError) as exc:
        ap.error(str(exc))
    except KeyboardInterrupt:
        logdir = args.logdir or args.experiment / "tensorboard"
    print(f"wrote {logdir}\nview: tensorboard --logdir {logdir}")


if __name__ == "__main__":
    main()
