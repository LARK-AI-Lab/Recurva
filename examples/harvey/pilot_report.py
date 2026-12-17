"""Summarize arbitrary Harvey cohorts (1 / 4 / 24 dev / 100 test) independently."""

import json
import random
from collections import defaultdict
from pathlib import Path

from examples.harvey.paths import store_path
from recurva.store import Store


def _bootstrap_ci95(values, *, resamples=2000, seed=0):
    """Deterministic percentile bootstrap 95% CI over paired task deltas."""
    n = len(values)
    if n < 2 or resamples <= 0:
        return None
    rng = random.Random(seed)
    means = []
    for _ in range(resamples):
        total = 0.0
        for _ in range(n):
            total += values[rng.randrange(n)]
        means.append(total / n)
    means.sort()
    lo = means[int(0.025 * (resamples - 1))]
    hi = means[int(0.975 * (resamples - 1))]
    return [round(lo, 6), round(hi, 6)]


def _scope_usage(root, expected_status):
    events = Store(store_path(root)).events()
    resources = defaultdict(
        lambda: {
            "returns": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "retries": 0,
            "failed_attempt_s": 0.0,
            "backoff_s": 0.0,
        }
    )
    terminal = None
    start = None
    for event in events:
        if event["type"] == "experiment.started" and start is None:
            start = event["t"]
        if event["type"] == "experiment.finished":
            terminal = event
        source = event.get("source", "")
        if event["type"] == "usage" and source.startswith("model:"):
            stats = resources[source.removeprefix("model:")]
            stats["returns"] += 1
            for field in ("input_tokens", "output_tokens"):
                stats[field] += int(event["amounts"][field])
            stats["retries"] += event["attempts"] - 1
            stats["failed_attempt_s"] += event["failed_s"]
            stats["backoff_s"] += event["retry_wait_s"]
    if terminal is None or terminal["status"] != expected_status or start is None:
        raise ValueError(f"Expected a terminal {expected_status} online experiment")
    return {
        "elapsed_wall_s": round(terminal["t"] - start, 3),
        "runtime_overhead": terminal["overhead"],
        "model_returns": dict(resources),
    }


def online_usage(root):
    current = _scope_usage(root, "completed")
    declaration = json.loads((root / "declaration.json").read_text())
    previous = declaration["execution"].get("recovered_base")
    if previous:
        current["recovered_from"] = {
            "run": previous,
            "usage_including_interrupted_task": _scope_usage(Path(previous), "failed"),
        }
    return current


def paired_report(inputs, results, *, bootstrap_resamples=2000, seed=0):
    expected = [(v["cohort"], v["arm"], v["task"]) for v in inputs]
    actual = [(v["cohort"], v["arm"], v["task"]) for v in results]
    if expected != actual or len(set(expected)) != len(expected):
        raise ValueError("Scored rows differ from the sealed inputs")
    cohort_names = list(dict.fromkeys(v["cohort"] for v in inputs))
    cohorts = {}
    for cohort in cohort_names:
        rows = [r for r in results if r["cohort"] == cohort]
        arms = {}
        by_arm = {}
        expected_n = None
        for arm in ("base", "h2-rear-k1"):
            group = [r for r in rows if r["arm"] == arm]
            by_arm[arm] = {r["task"]: r for r in group}
            known = [r for r in group if r["status"] in ("graded", "known_task_failure")]
            n = len(group)
            if n == 0 or (expected_n is not None and n != expected_n):
                raise ValueError(f"Unexpected Harvey denominator for cohort {cohort!r}")
            expected_n = n
            arms[arm] = {
                "n": n,
                "n_delivered": sum(r["answer"] is not None for r in group),
                "n_ungraded": n - len(known),
                "macro_partial": sum(r["partial"] for r in known) / n if len(known) == n else None,
                "all_pass_rate": sum(r["all_pass"] for r in known) / n if len(known) == n else None,
                "online": online_usage(Path(group[0]["run"])),
            }
        if list(by_arm["base"]) != list(by_arm["h2-rear-k1"]):
            raise ValueError(f"Paired Harvey task lists differ for cohort {cohort!r}")
        paired = []
        area_groups = defaultdict(list)
        for tid, base in by_arm["base"].items():
            h2 = by_arm["h2-rear-k1"][tid]
            graded = base["status"] != "ungraded" and h2["status"] != "ungraded"
            if graded and base["n_criteria"] != h2["n_criteria"]:
                raise ValueError("Paired Harvey outputs used different numbers of criteria")
            row = {
                "task": tid,
                "area": tid.split("/", 1)[0],
                "base_status": base["status"],
                "h2_status": h2["status"],
                "base_partial": base["partial"] if base["status"] != "ungraded" else None,
                "h2_partial": h2["partial"] if h2["status"] != "ungraded" else None,
                "partial_delta": h2["partial"] - base["partial"] if graded else None,
                "n_criteria": base.get("n_criteria") if graded else None,
            }
            paired.append(row)
            area_groups[row["area"]].append(row)
        changes = [p["partial_delta"] for p in paired if p["partial_delta"] is not None]
        complete = len(changes) == len(paired)
        by_area = {}
        for area in sorted(area_groups):
            items = area_groups[area]
            area_changes = [x["partial_delta"] for x in items if x["partial_delta"] is not None]
            area_complete = len(area_changes) == len(items)
            by_area[area] = {
                "n": len(items),
                "base_macro_partial": (
                    sum(x["base_partial"] for x in items) / len(items) if area_complete else None
                ),
                "h2_macro_partial": (
                    sum(x["h2_partial"] for x in items) / len(items) if area_complete else None
                ),
                "macro_partial_delta": (sum(area_changes) / len(items) if area_complete else None),
            }
        cohorts[cohort] = {
            "arms": arms,
            "paired": paired,
            "by_area": by_area,
            "macro_partial_delta": sum(changes) / len(paired) if complete else None,
            "macro_partial_delta_ci95": (
                _bootstrap_ci95(changes, resamples=bootstrap_resamples, seed=seed)
                if complete
                else None
            ),
        }
    return cohorts


def _fmt(val, signed=False):
    if val is None:
        return "N/A"
    return f"{val:+.4f}" if signed else f"{val:.4f}"


def render_markdown(report):
    """Render a paired Harvey report dictionary into a concise Markdown summary."""
    lines = ["# Harvey LAB Paired Evaluation Report", ""]
    lines.append(
        "| Cohort | N | Base Macro Partial | H2 Macro Partial | "
        "Δ (H2 − Base) | 95% Bootstrap CI | Base All-Pass | H2 All-Pass |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: | --- | ---: | ---: |")
    for cohort, data in report.items():
        base = data["arms"]["base"]
        h2 = data["arms"]["h2-rear-k1"]
        ci = data.get("macro_partial_delta_ci95")
        ci_str = f"[{ci[0]:+.4f}, {ci[1]:+.4f}]" if ci else "N/A"
        lines.append(
            f"| {cohort} | {base['n']} | {_fmt(base['macro_partial'])} | "
            f"{_fmt(h2['macro_partial'])} | {_fmt(data['macro_partial_delta'], signed=True)} | "
            f"{ci_str} | {_fmt(base['all_pass_rate'])} | {_fmt(h2['all_pass_rate'])} |"
        )
    lines.append("")
    for cohort, data in report.items():
        lines.append(f"## Cohort: `{cohort}`")
        lines.append("")
        by_area = data.get("by_area") or {}
        if len(by_area) > 1:
            lines.append("| Practice Area | N | Base | H2 | Δ (H2 − Base) |")
            lines.append("| --- | ---: | ---: | ---: | ---: |")
            for area, stats in by_area.items():
                delta_str = _fmt(stats["macro_partial_delta"], signed=True)
                lines.append(
                    f"| {area} | {stats['n']} | {_fmt(stats['base_macro_partial'])} | "
                    f"{_fmt(stats['h2_macro_partial'])} | {delta_str} |"
                )
            lines.append("")
        lines.append("| Task | Base | H2 | Δ (H2 − Base) | Status (Base / H2) |")
        lines.append("| --- | ---: | ---: | ---: | --- |")
        for row in data["paired"]:
            lines.append(
                f"| `{row['task']}` | {_fmt(row.get('base_partial'))} | "
                f"{_fmt(row.get('h2_partial'))} | {_fmt(row['partial_delta'], signed=True)} | "
                f"{row['base_status']} / {row['h2_status']} |"
            )
        lines.append("")
    return "\n".join(lines)
