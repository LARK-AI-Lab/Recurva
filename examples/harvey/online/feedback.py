"""Pure Harvey stage validation shared with the original adapter."""

import json
from pathlib import PurePosixPath

from .planner import digest, no_scores


def validate_harness(files, *, baseline_names=()):
    if (
        not isinstance(files, dict)
        or not files
        or len(files) > 64
        or not set(baseline_names) <= set(files)
    ):
        raise ValueError("online harness must retain its baseline files")
    total = 0
    for name, text in files.items():
        if not isinstance(name, str) or not isinstance(text, str) or "\x00" in text:
            raise ValueError("online harness files must be UTF-8 text")
        path = PurePosixPath(name)
        if (
            path.is_absolute()
            or str(path) != name
            or not path.parts
            or any(part in (".", "..", ".git") for part in path.parts)
            or ":" in name
        ):
            raise ValueError("unsafe online harness path")
        size = len(text.encode("utf-8"))
        if size > 256 * 1024:
            raise ValueError("online harness file exceeds bound")
        total += size
    if total > 1024 * 1024:
        raise ValueError("online harness tree exceeds bound")
    return dict(files)


def validate_feedback(plan, envelope, *, baseline_files):
    """Pure exact next-envelope validation; carries no source/read authority."""
    if not isinstance(envelope, dict) or set(envelope) != {"plan", "outcome", "files", "artifacts"}:
        raise ValueError("online feedback envelope changed")
    no_scores(envelope)
    if plan is None or envelope["plan"] != json.loads(json.dumps(plan.to_dict())):
        raise ValueError("online feedback plan differs from exact next stage")
    observation = envelope["outcome"]
    refs = envelope["artifacts"]
    if not isinstance(refs, dict) or observation.get("outcome_ref") not in refs:
        raise ValueError("online outcome artifact missing")
    for ref, payload in refs.items():
        if ref != digest(payload):
            raise ValueError("online evidence artifact identity mismatch")
    files = validate_harness(envelope["files"], baseline_names=baseline_files)
    payload = refs[observation["outcome_ref"]]
    if (
        payload.get("task_id") != plan.task_id
        or payload.get("phase") != plan.phase
        or payload.get("harness") != files
    ):
        raise ValueError("Online task/phase/harness evidence lineage changed")
    if plan.phase == "reflect":
        from .protocol import parse_experience

        successful = payload.get("execution", {}).get("status") == "ok"
        experience = parse_experience(payload.get("reflection", "")) if successful else {}
        if payload.get("experience") != (experience if successful else {}) or observation.get(
            "delivered"
        ) != (successful and bool(experience)):
            raise ValueError("Only complete author experience may enter the online library")
    harness_ref = digest(files)
    if observation.get("harness_ref") != harness_ref:
        raise ValueError("online outcome harness identity mismatch")
    return observation
