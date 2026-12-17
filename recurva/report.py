"""Observe an experiment from its event log.

    python -m recurva.report <experiment-dir> [--csv metrics.csv] [--html report.html]

Prints the run tree (status, steps, objectives, cost, duration) and per-run
curves; optionally exports all metric points as CSV and a self-contained HTML
page with SVG line charts. The report is a Developer view: sealed (Y) records
are included and marked.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .store import Store


@dataclass
class RunInfo:
    id: str
    layer: str
    parent: str | None
    kind: str = ""
    label: str = ""
    started: float = 0.0
    finished: float | None = None
    status: str = "running"
    steps: int = 0
    error: str | None = None
    retained: list[str] = field(default_factory=list)
    objective_x: dict[str, Any] = field(default_factory=dict)
    objective_y: dict[str, Any] = field(default_factory=dict)
    cost: dict[str, float] = field(default_factory=dict)
    children: list[str] = field(default_factory=list)
    points: list[dict[str, Any]] = field(default_factory=list)  # curve points
    last_t: float = 0.0  # time of this run's latest event (liveness)
    active: set[str] = field(default_factory=set)  # running evaluations/executions
    usage: dict[str, dict[str, float]] = field(default_factory=dict)  # source(*sealed) -> amounts
    latencies: list[float] = field(default_factory=list)  # model call latencies (s)
    retried_calls: int = 0  # model calls that needed more than one attempt
    retry_wait_s: float = 0.0
    failed_s: float = 0.0  # time lost in failed attempts (hung or broken requests)

    overhead: dict[str, float] = field(default_factory=dict)  # experiment totals on the root

    @property
    def duration(self) -> float | None:
        return None if self.finished is None else self.finished - self.started


def load(root: str | Path) -> tuple[dict[str, RunInfo], list[str]]:
    runs: dict[str, RunInfo] = {}
    roots: list[str] = []
    cand_step: dict[str, int] = {}
    for ev in Store(root).events():
        t, rid = ev["type"], str(ev.get("run") or "")
        if t == "run.started":
            info = RunInfo(
                rid, ev["layer"], ev.get("parent"), ev.get("kind", ""), ev.get("label", ""), ev["t"]
            )
            runs[rid] = info
            if info.parent and info.parent in runs:
                runs[info.parent].children.append(rid)
            elif not info.parent:
                roots.append(rid)
            continue
        found = runs.get(rid) if rid else None
        if found is None:
            continue
        info = found
        info.last_t = ev["t"]
        if t == "experiment.finished":
            info.overhead = ev.get("overhead", {})
        elif t == "run.resumed":
            info.status, info.finished = "running", None
            info.active.clear()
            info.overhead.clear()
        elif t == "step.started":
            info.steps = max(info.steps, int(ev.get("step", 0)))
        elif t in ("eval.started", "execution.started"):
            info.active.add(f"{ev.get('role', 'exec')}:{ev.get('suite', '')}:{ev['candidate']}")
        elif t in ("eval.finished", "eval.failed", "execution.finished", "execution.failed"):
            info.active.discard(f"{ev.get('role', 'exec')}:{ev.get('suite', '')}:{ev['candidate']}")
        if t == "usage":
            key = ev.get("source", "") + ("*" if ev.get("sealed") else "")
            bucket = info.usage.setdefault(key, defaultdict(float))
            for k, v in ev.get("amounts", {}).items():
                bucket[k] += float(v)
            if "latency_s" in ev:
                info.latencies.append(float(ev["latency_s"]))
            if int(ev.get("attempts", 1)) > 1:
                info.retried_calls += 1
                info.retry_wait_s += float(ev.get("retry_wait_s", 0.0))
                info.failed_s += float(ev.get("failed_s", 0.0))
        if t == "run.finished":
            info.finished = ev["t"]
            info.status = ev.get("status", info.status)
            info.steps = ev.get("steps", info.steps)
            info.error = ev.get("error")
            info.retained = ev.get("retained", [])
            info.objective_x = ev.get("objective_x", {})
            info.objective_y = ev.get("objective_y", {})
            info.cost = ev.get("cost", {})
        elif t == "commit":
            cand_step[ev["candidate"]["id"]] = ev["step"]
        elif t == "eval.finished":
            for name, value in ev["record"]["metrics"].items():
                info.points.append(
                    {
                        "run": rid,
                        "layer": info.layer,
                        "step": cand_step.get(ev["candidate"], 0),
                        "candidate": ev["candidate"],
                        "series": f"{ev['role']}:{ev['suite']}:{name}",
                        "value": value,
                        "sealed": ev.get("sealed", False),
                        "t": ev["t"],
                    }
                )
        elif t == "metric":
            info.points.append(
                {
                    "run": rid,
                    "layer": info.layer,
                    "step": ev.get("step", 0),
                    "candidate": "",
                    "series": f"metric:{ev['name']}",
                    "value": ev["value"],
                    "sealed": ev.get("sealed", False),
                    "t": ev["t"],
                }
            )
    return runs, roots


def _fmt_obj(values: dict[str, Any]) -> str:
    vals = [v for v in values.values() if isinstance(v, (int, float))]
    if not vals:
        return "-"
    return f"best={max(vals):.4g} n={len(vals)}"


def _fmt_cost(cost: dict[str, float]) -> str:
    keys = ("input_tokens", "output_tokens", "cost_usd", "evaluations", "child_runs")
    return " ".join(f"{k}={cost[k]:.6g}" for k in keys if k in cost)


def tree_text(runs: dict[str, RunInfo], roots: list[str]) -> str:
    lines: list[str] = []

    def walk(rid: str, indent: str) -> None:
        r = runs[rid]
        if r.duration is not None:
            dur = f"{r.duration:.1f}s"
        else:
            idle = time.time() - r.last_t if r.last_t else 0.0
            dur = (
                f"running {time.time() - r.started:.0f}s, {len(r.active)} active, idle {idle:.0f}s"
            )
        label = f" [{r.label}]" if r.label else ""
        lines.append(
            f"{indent}{r.id}{label} <{r.kind}> {r.status} steps={r.steps} {dur} "
            f"X({_fmt_obj(r.objective_x)}) Y*({_fmt_obj(r.objective_y)}) retained={r.retained} "
            f"{_fmt_cost(r.cost)}"
        )
        if r.error:
            lines.append(f"{indent}  error: {r.error}")
        for c in r.children:
            walk(c, indent + "  ")

    for root in roots:
        walk(root, "")
    lines.append("(* = sealed Y, developer view)")
    lines += cost_lines(runs) + latency_lines(runs)
    overhead = runs[roots[0]].overhead if roots else {}
    if overhead:
        lines.append(
            "framework overhead: {store_s}s store + {ledger_s}s ledger of {wall_s}s wall "
            "({pct:.4f}%)".format(pct=100 * overhead.get("fraction", 0.0), **overhead)
        )
    return "\n".join(lines)


def cost_lines(runs: dict[str, RunInfo]) -> list[str]:
    """Usage by source across the experiment (* = sealed)."""
    total: dict[str, dict[str, float]] = {}
    for r in runs.values():
        for src, amounts in r.usage.items():
            bucket = total.setdefault(src, defaultdict(float))
            for k, v in amounts.items():
                bucket[k] += v
    if not total:
        return []
    first = ("input_tokens", "output_tokens", "model_calls", "cost_usd")
    out = ["usage by source:"]
    for src in sorted(total):
        amounts = total[src]
        order = [k for k in first if k in amounts] + sorted(k for k in amounts if k not in first)
        shown = " ".join(f"{k}={amounts[k]:.6g}" for k in order)
        out.append(f"  {src or '(none)'}: {shown}")
    return out


def latency_lines(runs: dict[str, RunInfo]) -> list[str]:
    lat = sorted(x for r in runs.values() for x in r.latencies)
    if not lat:
        return []

    def q(p: float) -> float:
        return lat[min(len(lat) - 1, int(p * len(lat)))]

    retried = sum(r.retried_calls for r in runs.values())
    waited = sum(r.retry_wait_s for r in runs.values())
    lost = sum(r.failed_s for r in runs.values())
    return [
        f"model calls: n={len(lat)} latency p50={q(0.5):.1f}s p90={q(0.9):.1f}s "
        f"max={lat[-1]:.1f}s mean={sum(lat) / len(lat):.1f}s; "
        f"retried={retried} ({lost:.0f}s in failed attempts, {waited:.0f}s backoff)"
    ]


def cost_estimate(runs: dict[str, RunInfo], prices: dict[str, float]) -> list[str]:
    """Token spend converted with prices in USD per million tokens.

    ``prices`` maps usage dimensions (``input_tokens``, ``output_tokens``) to a
    price; sources marked ``*`` are sealed (e.g. Y judging) but still paid for.
    """
    per_source: dict[str, float] = defaultdict(float)
    for r in runs.values():
        for src, amounts in r.usage.items():
            for dim, price in prices.items():
                per_source[src] += amounts.get(dim, 0.0) * price / 1e6
    total = sum(per_source.values())
    if not total:
        return []
    out = [f"estimated cost: ${total:.2f}"]
    out += [
        f"  {src}: ${v:.2f}" for src, v in sorted(per_source.items(), key=lambda kv: -kv[1]) if v
    ]
    return out


def write_csv(runs: dict[str, RunInfo], path: Path) -> int:
    rows = [p for r in runs.values() for p in r.points]
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(
            fh, fieldnames=["run", "layer", "step", "candidate", "series", "value", "sealed", "t"]
        )
        w.writeheader()
        w.writerows(rows)
    return len(rows)


def _svg(points: list[dict[str, Any]], width: int = 520, height: int = 220) -> str:
    series: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for p in points:
        series[p["series"]].append((float(p["step"]), float(p["value"])))
    xs = [x for s in series.values() for x, _ in s] or [0.0]
    ys = [y for s in series.values() for _, y in s] or [0.0]
    x0, x1 = min(xs), max(xs) if max(xs) > min(xs) else min(xs) + 1
    y0, y1 = min(ys), max(ys) if max(ys) > min(ys) else min(ys) + 1
    pad = 30
    palette = ["#2563eb", "#dc2626", "#059669", "#d97706", "#7c3aed", "#0891b2"]

    def sx(x: float) -> float:
        return pad + (x - x0) / (x1 - x0) * (width - 2 * pad)

    def sy(y: float) -> float:
        return height - pad - (y - y0) / (y1 - y0) * (height - 2 * pad)

    parts = [
        f'<svg width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg">',
        f'<rect width="{width}" height="{height}" fill="white" stroke="#ddd"/>',
        f'<text x="4" y="{pad - 8}" font-size="10">{y1:.3g}</text>',
        f'<text x="4" y="{height - pad}" font-size="10">{y0:.3g}</text>',
    ]
    for i, (name, pts) in enumerate(sorted(series.items())):
        color = palette[i % len(palette)]
        pts.sort()
        path = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in pts)
        parts.append(f'<polyline fill="none" stroke="{color}" stroke-width="1.5" points="{path}"/>')
        parts += [
            f'<circle cx="{sx(x):.1f}" cy="{sy(y):.1f}" r="2.5" fill="{color}"/>' for x, y in pts
        ]
        parts.append(
            f'<text x="{width - 200}" y="{14 + 12 * i}" font-size="10" fill="{color}">'
            f"{html.escape(name)}</text>"
        )
    parts.append("</svg>")
    return "".join(parts)


def write_html(runs: dict[str, RunInfo], roots: list[str], path: Path) -> None:
    body = [f"<h2>Run tree</h2><pre>{html.escape(tree_text(runs, roots))}</pre>"]
    for r in runs.values():
        if r.points:
            body.append(
                f"<h3>{html.escape(r.id)} ({html.escape(r.layer)}) — {html.escape(r.status)}</h3>"
            )
            body.append(_svg(r.points))
    path.write_text(
        "<!doctype html><meta charset='utf-8'><title>Recurva experiment</title>"
        "<body style='font-family:sans-serif'>" + "".join(body) + "</body>",
        encoding="utf-8",
    )


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("root", type=Path)
    ap.add_argument("--csv", type=Path)
    ap.add_argument("--html", type=Path)
    ap.add_argument("--json", action="store_true", help="print run summaries as JSON")
    ap.add_argument(
        "--price",
        default="",
        help="USD per million tokens, e.g. 'input_tokens=0.3,output_tokens=1.2'",
    )
    args = ap.parse_args()
    runs, roots = load(args.root)
    if args.json:
        print(
            json.dumps(
                {
                    # points is a curve, not a summary; active is a set, which JSON has no type for
                    k: {**v.__dict__, "points": len(v.points), "active": sorted(v.active)}
                    for k, v in runs.items()
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(tree_text(runs, roots))
        if args.price:
            prices = {k: float(v) for k, v in (kv.split("=") for kv in args.price.split(","))}
            print("\n".join(cost_estimate(runs, prices)))
    messages = sys.stderr if args.json else sys.stdout
    if args.csv:
        print(f"wrote {write_csv(runs, args.csv)} points to {args.csv}", file=messages)
    if args.html:
        write_html(runs, roots, args.html)
        print(f"wrote {args.html}", file=messages)


if __name__ == "__main__":
    main()
