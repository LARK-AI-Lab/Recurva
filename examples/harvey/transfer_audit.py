"""Verify LAB read-tool returns and editor requests for prior same-domain experiences."""

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

from examples.harvey.author_trajectory import (
    COMPACT_FORMAT,
    FORMAT,
    HISTORY_BYTES,
    MARKER,
    TOOL_BYTES,
    editor_messages,
)
from examples.harvey.lab_executor import _public
from examples.harvey.online.protocol import evidence_files
from examples.harvey.paths import store_path
from recurva import Snapshot
from recurva.store import Store

EDITORS = {"propose_invariant", "propose_domain", "compose"}


def _presented_tool_replies(messages, *, compact):
    """Find the strongest tool text carried in a request that returned an assistant message."""
    history, pending = [], []
    presented = {}
    for index, msg in enumerate(messages):
        if "attempt" in msg:
            history.clear()
            pending.clear()
            continue
        if msg.get("role") == "assistant" and pending:
            # LAB strips the system/user prefix from the saved attempt. The projection
            # only uses tool replies, so their transmitted content is still reconstructible.
            outgoing = editor_messages(history) if compact else history
            still_clipped = []
            for original_index, history_index in pending:
                raw = history[history_index]["content"]
                sent = outgoing[history_index]["content"]
                if sent == raw:
                    presented[original_index] = "full"
                else:
                    if sent and sent != MARKER:
                        presented[original_index] = "partial"
                    still_clipped.append((original_index, history_index))
            pending = still_clipped
        if msg.get("role") == "tool":
            pending.append((index, len(history)))
        history.append(msg)
    return presented


def read_results(messages, name, text, *, presented=None):
    """Match a read call to its tool reply within the same assistant turn."""
    paths = {
        prefix + name
        for prefix in ("/workspace/documents/evidence/", "documents/evidence/", "evidence/")
    }
    pending = {}
    full = partial = 0
    full_presented = partial_presented = 0
    for index, msg in enumerate(messages):
        if "attempt" in msg or msg.get("role") == "assistant":
            pending.clear()
        if msg.get("role") == "assistant":
            for call in msg.get("tool_calls") or []:
                fn = call.get("function", {})
                if fn.get("name") != "read" or not call.get("id"):
                    continue
                try:
                    args = json.loads(fn["arguments"])
                except (KeyError, ValueError, TypeError):
                    continue
                if not isinstance(args, dict) or args.get("file_path") not in paths:
                    continue
                offset, limit = args.get("offset"), args.get("limit")
                if any(v is not None and type(v) is not int for v in (offset, limit)):
                    continue
                start = offset or 0
                expected = "\n".join(text.split("\n")[start : start + limit if limit else None])
                if expected:
                    pending[call["id"]] = expected
        elif msg.get("role") == "tool":
            expected = pending.pop(msg.get("tool_call_id"), None)
            if expected is not None and msg.get("content") == expected:
                complete = expected == text
                full += complete
                partial += not complete
                if presented is not None:
                    projection = presented.get(index)
                    full_presented += complete and projection == "full"
                    partial_presented += projection == "partial" or (
                        projection == "full" and not complete
                    )
    result = {"full_reads": full, "partial_reads": partial}
    if presented is not None:
        result.update(
            full_reads_presented=full_presented, partial_reads_presented=partial_presented
        )
    return result


def _compact_projection(root):
    execution = json.loads((root / "declaration.json").read_text()).get("execution", {})
    format_name = execution.get("trajectory_format", "raw-lab-messages/v1")
    if format_name in (FORMAT, "raw-lab-messages/v1"):
        return False
    limits = execution.get("editor_context_limits_bytes", {})
    if format_name == COMPACT_FORMAT and (limits.get("tool"), limits.get("history")) == (
        TOOL_BYTES,
        HISTORY_BYTES,
    ):
        return True
    raise ValueError("Cannot reconstruct the declared Harvey editor request projection")


def _pairs_count(rows, key):
    return len({(row["source"], row["target"]) for row in rows if row[key]})


def audit(root):
    seal = json.loads((root / "sealed.json").read_text())
    compact = _compact_projection(root)
    store = Store(store_path(root))
    physical = {}
    for path in (root / "attempts").glob("*/documents/evidence/stage.json"):
        stage = json.loads(path.read_text())
        if stage["phase"] in EDITORS:
            physical.setdefault((stage["task_id"], stage["phase"]), []).append(path.parents[2])
    rows = []
    eligible = set()
    seen = set()
    for cursor, task in enumerate(seal["tasks"]):
        tid = task["task_id"]
        pool = task["head"]["snapshots"]
        available = [
            x
            for x in seal["experiences"]
            if x["cursor"] < cursor and x["domain"] == tid.split("/")[0]
        ]
        eligible.update((entry["task_id"], tid) for entry in available)
        fresh = pool.keys() - seen
        seen.update(fresh)
        if not available:
            continue
        payloads = [
            store.read_json(Snapshot.from_json(snap)) for snap in (pool[ref] for ref in fresh)
        ]
        for phase in sorted(EDITORS):
            matches = [p for p in payloads if p.get("task_id") == tid and p.get("phase") == phase]
            if not matches:
                continue
            if len(matches) != 1:
                raise ValueError("Ambiguous sealed Harvey editor result")
            sealed = matches[0]
            attempts = []
            for folder in physical.get((tid, phase), []):
                trajectory = folder / "trajectory.full.json"
                if trajectory.is_file():
                    raw = trajectory.read_text()
                    if _public(raw) == sealed["trajectory"]:
                        attempts.append((folder, json.loads(raw)))
            if len(attempts) != 1:
                raise ValueError(
                    "Cannot uniquely bind the sealed trajectory to its physical attempt"
                )
            folder, messages = attempts[0]
            presented = _presented_tool_replies(messages, compact=compact)
            refs = tuple(x["experience_ref"] for x in available)
            projection = evidence_files(
                SimpleNamespace(
                    evidence_refs=(), library_refs=refs, task_id=tid, phase=phase, mode="improve"
                ),
                {ref: store.read_json(Snapshot.from_json(pool[ref])) for ref in refs},
            )
            for entry in available:
                src = entry["task_id"]
                name = f"context/library/harnesses/{src.replace('/', '__')}/EXPERIENCE.md"
                expected = projection[name]
                mounted = folder / "documents/evidence" / name
                if not mounted.is_file() or mounted.read_text() != expected:
                    raise ValueError(
                        "Mounted library file differs from the prior sealed experience"
                    )
                rows.append(
                    {
                        "source": src,
                        "target": tid,
                        "phase": phase,
                        "available": True,
                        **read_results(messages, name, expected, presented=presented),
                    }
                )
    return {
        "eligible_task_pairs": len(eligible),
        "pairs_with_full_read": _pairs_count(rows, "full_reads"),
        "pairs_with_partial_read": _pairs_count(rows, "partial_reads"),
        "pairs_with_full_read_presented": _pairs_count(rows, "full_reads_presented"),
        "pairs_with_partial_read_presented": _pairs_count(rows, "partial_reads_presented"),
        "measurement": (
            "Lower bound from LAB read calls with matched paths, IDs and exact returned text. "
            "Presented counts use the declared projection for later successful editor requests. "
            "Bash and other tool paths are outside this measurement."
        ),
        "editors": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    print(json.dumps(audit(parser.parse_args().run), ensure_ascii=False, indent=2))
