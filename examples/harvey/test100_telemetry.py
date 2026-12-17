"""Summarize observed usage and mechanisms from sealed Harvey test runs."""

import json
import re
from collections import Counter
from pathlib import Path

from examples.harvey.paths import store_path
from recurva.store import Store

from . import harness_audit, transfer_audit

ARMS = ("base", "h2-rear-k1")
VISIBILITIES = ("visible", "sealed")
TOKEN_FIELDS = ("input_tokens", "output_tokens", "model_calls")
RETRY_FIELDS = ("retries", "retried_calls", "failed_attempt_s", "backoff_s")
RUNTIME_FIELDS = ("wall_s", "store_s", "ledger_s")


def _usage():
    return dict.fromkeys((*TOKEN_FIELDS, *RETRY_FIELDS), 0) | {"retry_categories": Counter()}


def _retry_category(error):
    reason = re.sub(r"^\d+s ", "", error).lower()
    http = re.match(r"http (\d{3})\b", reason)
    if http:
        status = http[1]
        if status != "429":
            return f"http_{status}"
        if "tpm_limit" in reason:
            return "http_429_tpm"
        if "rpm_limit" in reason:
            return "http_429_rpm"
        if "concurrent" in reason or "并发限流" in reason:
            return "http_429_concurrency"
        return "http_429_unspecified"
    if "terminal provider usage" in reason or "missing prompt usage" in reason:
        return "missing_or_invalid_usage"
    if reason.startswith("no choices in response"):
        return "missing_choices"
    if "timeout" in reason or "timed out" in reason:
        return "timeout"
    if reason.startswith("transport error"):
        return "transport"
    return "other"


def _record_usage(target, amounts, receipt):
    for field in TOKEN_FIELDS:
        target[field] += int(amounts.get(field, 0))
    retries = receipt.get("attempts", 1) - 1
    errors = receipt.get("errors", [])
    if retries < 0 or len(errors) > retries:
        raise ValueError("Harvey retry categories disagree with the recorded attempt count")
    target["retries"] += retries
    target["retried_calls"] += bool(retries)
    target["failed_attempt_s"] += receipt.get("failed_s", 0.0)
    target["backoff_s"] += receipt.get("retry_wait_s", 0.0)
    target["retry_categories"].update(_retry_category(error) for error in errors)
    if len(errors) < retries:
        target["retry_categories"]["unavailable"] += retries - len(errors)


def _add_usage(total, usage):
    for field in (*TOKEN_FIELDS, *RETRY_FIELDS):
        total[field] += usage[field]
    total["retry_categories"].update(usage["retry_categories"])


def _runtime(records):
    runtime = {
        field: round(sum(item[field] for item in records), 3) if records else None
        for field in RUNTIME_FIELDS
    }
    runtime["sessions"] = len(records)
    runtime["fraction"] = (
        round((runtime["store_s"] + runtime["ledger_s"]) / runtime["wall_s"], 6)
        if runtime["wall_s"]
        else None
    )
    return runtime


def _arm_telemetry(root):
    if not (root / "sealed.json").is_file():
        raise ValueError(f"Harvey online arm has no seal at {root}")
    store_dir = store_path(root)
    if not (store_dir / "objects").is_dir():
        raise ValueError(f"Harvey online arm has no object store at {root}")
    store = Store(store_dir)
    models = {}
    started = None
    terminal = None
    timings = []
    last = None
    for event in store.events():
        if event["type"] == "experiment.resumed" and event.get("already_finished") is True:
            continue
        last = event
        if event["type"] == "experiment.started" and started is None:
            started = event["t"]
        if event["type"] == "experiment.finished":
            terminal = event
            if "overhead" in event:
                timings.append(event["overhead"])
        if event["type"] != "usage" or not any(field in event["amounts"] for field in TOKEN_FIELDS):
            continue
        visibility = "sealed" if event["sealed"] else "visible"
        key = (visibility, event["source"], event.get("model"))
        if key not in models:
            models[key] = _usage()
        _record_usage(models[key], event["amounts"], event)
    if started is None or terminal is None or terminal is not last:
        raise ValueError(f"Harvey online arm has no terminal experiment at {root}")
    if terminal["status"] != "completed":
        raise ValueError(f"Harvey online arm is incomplete at {root}")

    usage = {visibility: _usage() for visibility in VISIBILITIES}
    for (visibility, _, _), observed in models.items():
        _add_usage(usage[visibility], observed)
    return {
        "started_t": started,
        "finished_t": terminal["t"],
        "elapsed_wall_s": round(terminal["t"] - started, 3),
        "runtime_overhead": _runtime(timings),
        "usage": usage,
        "by_model": [
            {"visibility": visibility, "source": source, "model": model, **observed}
            for (visibility, source, model), observed in models.items()
        ],
    }


def _mechanisms(root):
    transfer = transfer_audit.audit(root)
    edits = harness_audit.audit(root)
    editors = transfer["editors"]
    tools = Counter(
        (item["kind"], item["status"]) for edit in edits for item in edit["tool_evidence"]
    )
    return {
        "eligible_task_pairs": transfer["eligible_task_pairs"],
        "pairs_with_full_read": transfer["pairs_with_full_read"],
        "pairs_with_partial_read": transfer["pairs_with_partial_read"],
        "pairs_with_full_read_presented": transfer["pairs_with_full_read_presented"],
        "pairs_with_partial_read_presented": transfer["pairs_with_partial_read_presented"],
        "full_reads": sum(row["full_reads"] for row in editors),
        "partial_reads": sum(row["partial_reads"] for row in editors),
        "full_reads_presented": sum(row["full_reads_presented"] for row in editors),
        "partial_reads_presented": sum(row["partial_reads_presented"] for row in editors),
        "harness_proposals": len(edits),
        "proposals_with_changes": sum(bool(edit["changed_files"]) for edit in edits),
        "proposals_installed": sum(edit["installed_in_rollout"] for edit in edits),
        "skill_manuals_read": tools["full_read", "verified"],
        "skill_scripts_returned": tools["script", "returned"],
        "skill_script_errors": tools["script", "error"],
    }


def _arm_totals(rows):
    usage = {visibility: _usage() for visibility in VISIBILITIES}
    elapsed = sum(row["elapsed_wall_s"] for row in rows)
    measured = [row["runtime_overhead"] for row in rows if row["runtime_overhead"]["sessions"]]
    runtime = _runtime(measured)
    runtime["sessions"] = sum(item["sessions"] for item in measured)
    for row in rows:
        for visibility in VISIBILITIES:
            _add_usage(usage[visibility], row["usage"][visibility])
    return {
        "sum_area_elapsed_wall_s": round(elapsed, 3),
        "runtime_overhead": runtime,
        "usage": usage,
    }


def _detached_judge(grading, areas):
    index = grading / "inputs.json"
    if not index.is_file():
        return None
    totals = {
        arm: {"answers_to_grade": 0, "answers_with_receipts": 0, "usage": None} for arm in ARMS
    }
    for i, answer in enumerate(json.loads(index.read_text())):
        if answer["cohort"] not in areas or answer["answer"] is None:
            continue
        arm = totals[answer["arm"]]
        arm["answers_to_grade"] += 1
        path = grading / f"answer-{i:02d}" / "judge-usage.jsonl"
        if not path.is_file():
            continue
        has_receipt = False
        with path.open() as records:
            for line in records:
                if line.strip():
                    receipt = json.loads(line)
                    if arm["usage"] is None:
                        arm["usage"] = _usage()
                    _record_usage(arm["usage"], receipt["usage"], receipt)
                    has_receipt = True
        arm["answers_with_receipts"] += has_receipt
    return totals


def telemetry(root, areas, *, grading=None):
    """Read charge events once per arm and keep detached judge receipts separate."""
    root = Path(root)
    grading = root / "graded" if grading is None else Path(grading)
    areas = list(dict.fromkeys(areas))
    if not areas:
        raise ValueError("Harvey telemetry requires at least one practice area")
    by_area = {}
    mechanisms = Counter()
    for area in areas:
        arms = {arm: _arm_telemetry(root / area / arm) for arm in ARMS}
        observed = _mechanisms(root / area / "h2-rear-k1")
        by_area[area] = {"arms": arms, "mechanisms": observed}
        mechanisms.update(observed)
    rows = [item for area in by_area.values() for item in area["arms"].values()]
    return {
        "online_elapsed_wall_s": round(
            max(row["finished_t"] for row in rows) - min(row["started_t"] for row in rows), 3
        ),
        "arms": {
            arm: _arm_totals([area["arms"][arm] for area in by_area.values()]) for arm in ARMS
        },
        "areas": by_area,
        "mechanisms": dict(mechanisms),
        "detached_judge": _detached_judge(grading, set(areas)),
    }


def _render_usage(arm, scope, stats):
    categories = (
        ", ".join(
            f"{category.replace('_', ' ')} ({count})"
            for category, count in sorted(stats["retry_categories"].items())
        )
        or "—"
    )
    return (
        f"| {arm} | {scope} | {stats['model_calls']:,} | {stats['input_tokens']:,} | "
        f"{stats['output_tokens']:,} | {stats['retries']:,} | {stats['failed_attempt_s']:.3f} | "
        f"{stats['backoff_s']:.3f} | {categories} |"
    )


def render_telemetry(data):
    """Render the aggregate measurements with the scope of each receipt source."""
    lines = [
        "## Execution telemetry",
        "",
        f"The online event timestamps span {data['online_elapsed_wall_s']:,.3f} seconds.",
        "",
        "| Arm | Area elapsed sum (s) | Recurva wall (s) | Store (s) | Ledger (s) |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for arm, summary in data["arms"].items():
        runtime = summary["runtime_overhead"]
        timing = " | ".join(
            "—" if runtime[field] is None else f"{runtime[field]:,.3f}" for field in RUNTIME_FIELDS
        )
        lines.append(f"| {arm} | {summary['sum_area_elapsed_wall_s']:,.3f} | {timing} |")
    lines.extend(
        [
            "",
            "Recurva wall, store and ledger times sum scheduler sessions across areas.",
            "",
            "| Arm | Scope | Model calls | Input tokens | Output tokens | Recorded retries | "
            "Failed attempt time (s) | Backoff (s) | Retry categories |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
        ]
    )
    for arm, summary in data["arms"].items():
        for visibility, stats in summary["usage"].items():
            lines.append(_render_usage(arm, visibility, stats))
    judge = data["detached_judge"]
    if judge is not None:
        for arm, summary in judge.items():
            coverage = f"{summary['answers_with_receipts']}/{summary['answers_to_grade']} answers"
            scope = f"Detached judge ({coverage})"
            if summary["usage"] is None:
                lines.append(f"| {arm} | {scope} | — | — | — | — | — | — | — |")
            else:
                lines.append(_render_usage(arm, scope, summary["usage"]))
    lines.extend(
        [
            "",
            "Retry counts cover failed attempts recorded on returned calls. Detached judge "
            "receipts include counts and timings. Error categories are unavailable for them.",
            "",
            "## Harness edits and experience reads",
            "",
        ]
    )
    values = data["mechanisms"]
    lines.extend(
        [
            f"- The LAB read tool returned verified full experience text for "
            f"{values['pairs_with_full_read']} of {values['eligible_task_pairs']} eligible "
            f"prior-task pairs and partial text for {values['pairs_with_partial_read']} pairs.",
            f"- Later editor requests that returned an assistant message contained full text for "
            f"{values['pairs_with_full_read_presented']} pairs and partial text for "
            f"{values['pairs_with_partial_read_presented']} pairs. These are lower bounds based "
            "on verified read-tool replies. Bash and other tool paths are outside the measurement.",
            f"- {values['proposals_with_changes']} of {values['harness_proposals']} proposals "
            f"changed the harness. {values['proposals_installed']} proposals were installed "
            "for rollouts.",
            f"- Retained rollouts had {values['skill_manuals_read']} verified skill manual reads, "
            f"{values['skill_scripts_returned']} script returns and "
            f"{values['skill_script_errors']} script errors.",
            "",
        ]
    )
    return lines
