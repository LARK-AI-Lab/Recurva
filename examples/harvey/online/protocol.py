# Portions adapted from Harness2, Copyright 2026 Google LLC.
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy at https://www.apache.org/licenses/LICENSE-2.0 .
# Unless required by applicable law or agreed to in writing, software distributed
# under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR
# CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""Pure ports of the pinned author's task-local evidence and experience rules.

The experience parser is the non-I/O part of selection._distil at Harness2
6868817518876de8fd170c6a8354daca273b6191 (lines 487-505).  Native Method remains
the only stage scheduler; this module neither dispatches nor grades anything.
"""

import difflib
import json
import re
from pathlib import PurePosixPath

from ..author_trajectory import ROLLOUT_BYTES, excerpt
from .planner import no_scores

STAGE_ATTEMPTS = 2
_EXP = re.compile(r"<experience>(.*?)</experience>", re.S)
_EDITS = re.compile(r"<edits>(.*?)</edits>", re.S)
_NOTES = re.compile(r"<notes>(.*?)</notes>", re.S)
# Same marker tripwire as pinned core/context.py, independent of rubric access.
GRADER_VERDICT_MARKERS = (
    "deterministic_eval_summary",
    "deterministic_eval_result",
    "judge_scope_and_deterministic_status",
    "Judge findings on the rendered result",
    '"passed_count"',
    '"pass_rate"',
    '"test_pass_rate"',
)
LABELS = {
    "reference": "base1",
    "propose_invariant": "inv1",
    "propose_domain": "dom1",
    "probe_invariant": "inv1",
    "probe_domain": "dom1",
    "compose": "agg1",
    "final": "agg1",
}


def actor_reasoning_effort(config):
    """Trusted actor-only option; absent legacy profiles send no effort field."""
    if "reasoning_effort" not in config:
        return None
    value = config["reasoning_effort"]
    if type(value) is not str or value != "low":
        raise ValueError("Online actor reasoning_effort must be exactly low")
    return value


def request_byte_limit(limits):
    """An explicit task-profile bound; legacy profiles retain the client default."""
    value = limits.get("max_request_bytes", 1_000_000)
    if type(value) is not int or not 1 <= value <= 4_000_000:
        raise ValueError("Online request byte limit must be an integer within 1..4000000")
    return value


def parse_experience(text):
    """Match the author's exact tag, key, duplicate-key and completeness rules."""
    edits = _EDITS.search(text)
    match = _EXP.search(text)
    if not match:
        return {}
    out = {}
    for line in match.group(1).strip().splitlines():
        if ":" in line:
            key, _, val = line.partition(":")
            key = key.strip().lower()
            if key in ("cue", "lesson", "evidence", "confidence"):
                out[key] = val.strip()
    if not all(out.get(key) for key in ("cue", "lesson", "evidence")):
        return {}
    if edits:
        out["edits"] = edits.group(1).strip()
    no_scores(out)
    assert_no_grader_verdicts({"EXPERIENCE.md": json.dumps(out)})
    return out


def assert_no_grader_verdicts(files):
    """The author's marker tripwire on the supported UTF-8 task surface."""
    for name, text in files.items():
        if any(marker in name or marker in text for marker in GRADER_VERDICT_MARKERS):
            raise ValueError("Harness or experience contains an author grader-verdict marker")


def proposal_notes(text):
    match = _NOTES.search(text)
    return match.group(1).strip() if match else text.strip()


def task_markdown(task_id, task, *, max_chars=12_000):
    """Pinned LabAdapter.task_prompt rendering; never includes task criteria."""
    parts = [
        f"# TASK {task_id}",
        f"**Title:** {task.get('title', '')}",
        f"**Work type:** {task.get('work_type', '')}",
    ]
    tags = task.get("tags") or []
    if tags:
        parts.append("**Tags:** " + ", ".join(str(x) for x in tags))
    parts.append("\n## Instructions\n" + str(task.get("instructions", "")).strip())
    deliverables = task.get("deliverables") or {}
    if deliverables:
        lines = [
            f"- `{name}`" + (f" — {desc}" if desc and desc != name else "")
            for name, desc in deliverables.items()
        ]
        parts.append("\n## Deliverables\n" + "\n".join(lines))
    return "\n\n".join(parts)[:max_chars]


def final_text(messages):
    return next(
        (
            m.get("content") or ""
            for m in reversed(messages)
            if m.get("role") == "assistant" and isinstance(m.get("content"), (str, type(None)))
        ),
        "",
    )


def validate_execution(result, *, phase):
    """Validate task observations, not physical process ownership (receipt owns that)."""
    execution = result.get("execution")
    if (
        not isinstance(execution, dict)
        or set(execution) != {"status", "error"}
        or execution["status"] not in ("ok", "failed")
        or not isinstance(execution["error"], str)
        or bool(execution["error"]) != (execution["status"] == "failed")
    ):
        raise ValueError("Stage execution observation changed")
    attempts = result.get("attempts")
    if not isinstance(attempts, list) or len(attempts) > (
        STAGE_ATTEMPTS if phase.startswith("propose_") or phase == "compose" else 1
    ):
        raise ValueError("Stage attempt bound changed")
    for number, attempt in enumerate(attempts, 1):
        if (
            not isinstance(attempt, dict)
            or set(attempt) != {"number", "status", "error", "notes"}
            or attempt["number"] != number
            or attempt["status"] not in ("accepted", "rejected", "failed")
            or not isinstance(attempt["error"], str)
            or not isinstance(attempt["notes"], str)
            or bool(attempt["error"]) != (attempt["status"] != "accepted")
        ):
            raise ValueError("Stage attempt record changed")
        if number < len(attempts) and attempt["status"] != "rejected":
            raise ValueError("Only a rejected edit may receive another attempt")
    if not isinstance(result.get("notes"), str):
        raise ValueError("Stage notes missing")
    return execution, attempts


def _dump(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def _render_documents(documents):
    return (
        "\n\n".join(
            f"----- FILE: {name} -----\n{text.strip() or '(empty file)'}"
            for name, text in documents.items()
        )
        or "(this run produced NO deliverables)"
    )


def evidence_files(plan, artifacts, *, author_context=False, compact=False):
    """Author-style named context, derived solely from declared prior artifact refs.

    Legacy actors also see the hash-named envelopes. Author and compact views
    expose the named projections, while the store retains the full evidence.
    """
    refs = plan.evidence_refs + plan.library_refs
    if any(ref not in artifacts for ref in refs):
        raise ValueError("Stage input evidence missing")
    result = {}
    if not author_context:
        result = {ref[-16:] + ".json": _dump(artifacts[ref]) for ref in refs}
        if len(result) != len(set(refs)):
            raise ValueError("Stage evidence file names collide")
    if plan.mode == "improve":
        result["stage.json"] = _dump({"phase": plan.phase, "task_id": plan.task_id})
    current = {artifacts[ref]["phase"]: artifacts[ref] for ref in plan.evidence_refs}
    reference = current.get("reference")
    baseline = reference["harness"] if reference else {}
    for phase, payload in current.items():
        label = LABELS[phase]
        if phase in ("reference", "probe_invariant", "probe_domain", "final"):
            body = payload["editor_trajectory"] if author_context else payload["trajectory"]
            if payload.get("execution", {}).get("status") == "failed":
                body += "\n\nExecution failed: " + payload["execution"]["error"]
            result[f"context/rollouts/{label}.md"] = (
                excerpt(body, ROLLOUT_BYTES) if compact else body
            )
            names = []
            for name, text in payload["documents"].items():
                names.append(f"- `{name}`")
                result[f"context/deliverables/{label}/{name}.txt"] = text
            result[f"context/deliverables/{label}/INDEX.md"] = (
                "\n".join(names) or "(no deliverable produced)"
            )
        if phase in ("propose_invariant", "propose_domain", "compose"):
            result[f"context/decisions/{label}.md"] = (
                payload.get("notes", "")
                or payload.get("execution", {}).get("error", "")
                or "No decision notes returned."
            )
    if plan.phase in ("compose", "reflect"):
        for phase in ("probe_invariant", "probe_domain", "final"):
            payload = current.get(phase)
            if payload is None:
                continue
            label = LABELS[phase]
            for name, text in payload["harness"].items():
                result[f"context/pool/{label}/harness/{name}"] = text
            result[f"context/pool/{label}/harness.diff"] = "".join(
                line
                for name in sorted(baseline.keys() | payload["harness"].keys())
                for line in difflib.unified_diff(
                    baseline.get(name, "").splitlines(keepends=True),
                    payload["harness"].get(name, "").splitlines(keepends=True),
                    fromfile=f"base/{name}",
                    tofile=f"{label}/{name}",
                )
            )
            result[f"context/pool/{label}/rollout.md"] = result[f"context/rollouts/{label}.md"]
            result[f"context/pool/{label}/produced.md"] = _render_documents(payload["documents"])
    if plan.phase == "reflect":
        for name, text in baseline.items():
            result[f"context/base_harness/{name}"] = text
        result["context/adoption.json"] = _dump(
            {
                "chosen_label": "agg1",
                "candidate_ids": {"A": "agg1"},
                "reason": "trivial pool: single final at k=1; delivered without a selector session",
            }
        )
    index = []
    for ref in plan.library_refs:
        payload = artifacts[ref]
        experience = payload.get("experience", {})
        if parse_experience(payload.get("reflection", "")) != experience or not experience:
            raise ValueError("Library entry lacks complete author experience")
        if (
            payload["task_id"].split("/", 1)[0] != plan.task_id.split("/", 1)[0]
            or payload["task_id"] == plan.task_id
        ):
            raise ValueError("Library entry is not a prior same-domain task")
        name = payload["task_id"].replace("/", "__")
        directory = f"context/library/harnesses/{name}"
        for path, text in payload["harness"].items():
            result[f"{directory}/harness/{path}"] = text
        text = [
            f"# {payload['task_id']}",
            "",
            "- adopted: `agg1`",
            "",
            "## Why this was chosen",
            "trivial pool: single final at k=1; delivered without a selector session",
            "",
        ]
        if experience.get("edits"):
            text += ["## What each edit did", experience["edits"], ""]
        text += ["## Transferable lesson"]
        text += [
            f"- **{field}**: {experience[field]}"
            for field in ("cue", "lesson", "evidence", "confidence")
            if experience.get(field)
        ]
        result[f"{directory}/EXPERIENCE.md"] = "\n".join(text) + "\n"
        index += [
            f"## `harnesses/{name}/`",
            f"- harness: `harnesses/{name}/harness/`",
            f"- why: `harnesses/{name}/EXPERIENCE.md`",
            f"- cue: {experience['cue']}",
            "",
        ]
    if index:
        result["context/library/INDEX.md"] = (
            "# Earlier tasks in this practice area\n\n" + "\n".join(index)
        )
    for path in result:
        rel = PurePosixPath(path)
        if rel.is_absolute() or str(rel) != path or any(p in (".", "..") for p in rel.parts):
            raise ValueError("Invalid projected evidence path")
    return result
