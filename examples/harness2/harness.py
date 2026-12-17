"""Harness surface: the editable file tree an improver may change.

Mirrors the Harness^2 OpenCode surface, adapted to our lightweight agent:

always-on (concatenated into the system prompt, shared character cap)
    systemprompt.md, guardrails.md, LongTermMEMORY.md, tool_guidance.md
on-demand
    skills/<name>/SKILL.md      frontmatter ``name`` + ``description`` (trigger);
                                only the index is always-on, the body is read
                                by the agent from /opt/harness when relevant
    skills/<name>/scripts/*     helper scripts for that skill
    scripts/<name>.py|.sh       shared helper scripts, run via bash

The fixed substrate (tool semantics, environment facts) is *not* part of the
tree, exactly like OpenCode's built-in prompt is not part of a Harness^2 tree.
"""

from __future__ import annotations

import hashlib
import json
import py_compile
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path

Tree = dict[str, str]

ALWAYS_ON = ("systemprompt.md", "guardrails.md", "LongTermMEMORY.md", "tool_guidance.md")
ALWAYS_ON_CAP = 24_000
FILE_CAP = 60_000
TREE_CAP = 400_000
_SKILL_RE = re.compile(r"^skills/[A-Za-z0-9_.-]+/(SKILL\.md|scripts/[A-Za-z0-9_.-]+)$")
_SCRIPT_RE = re.compile(r"^scripts/[A-Za-z0-9_.-]+\.(py|sh)$")
_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
# Tripwire for the grader's own output entering a harness or the library: upstream's
# GRADER_VERDICT_MARKERS (core/context.py) plus WorkBuddy grader artifact names. Ordinary
# words such as "rubric" or "tests" are not grader output (prompts say there is no rubric,
# and a model may say so too), so they are not markers.
GRADER_MARKERS = (
    "deterministic_eval_summary",
    "deterministic_eval_result",
    "judge_scope_and_deterministic_status",
    "Judge findings on the rendered result",
    '"passed_count"',
    '"pass_rate"',
    '"test_pass_rate"',
    "llm_judge_component_score",
    "gold_answer",
    "test_verify.py",
    "judge.yaml",
    "reward.json",
    "score.json",
)
_LEAK = re.compile("|".join(re.escape(m) for m in GRADER_MARKERS))

SEED: Tree = {
    "systemprompt.md": "",
    "guardrails.md": "",
    "LongTermMEMORY.md": "",
    "tool_guidance.md": "",
}

HARNESS_MOUNT = "/opt/harness"


def allowed_path(rel: str) -> bool:
    return rel in ALWAYS_ON or bool(_SKILL_RE.match(rel)) or bool(_SCRIPT_RE.match(rel))


def frontmatter(text: str) -> dict[str, str]:
    m = _FRONTMATTER.match(text)
    if not m:
        return {}
    out: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip().strip('"')
    return out


def skills(tree: Mapping[str, str]) -> list[tuple[str, str, str]]:
    """(name, description, path) for every skill, sorted."""
    found = []
    for rel, text in tree.items():
        if rel.startswith("skills/") and rel.endswith("/SKILL.md"):
            fm = frontmatter(text)
            found.append((fm.get("name", rel.split("/")[1]), fm.get("description", ""), rel))
    return sorted(found)


def validate(tree: Mapping[str, str]) -> None:
    """Raise ValueError with actionable text; the message is fed back to the improver."""
    errors: list[str] = []
    for rel in tree:
        if not allowed_path(rel):
            errors.append(f"path not on the harness surface: {rel}")
        if len(tree[rel]) > FILE_CAP:
            errors.append(f"{rel}: {len(tree[rel])} chars exceeds per-file cap {FILE_CAP}")
    for rel in ALWAYS_ON:
        if rel not in tree:
            errors.append(f"missing always-on file {rel} (may be empty)")
    always = sum(len(tree.get(r, "")) for r in ALWAYS_ON) + sum(
        len(n) + len(d) + 8 for n, d, _ in skills(tree)
    )
    if always > ALWAYS_ON_CAP:
        errors.append(
            f"always-on text {always} chars exceeds cap {ALWAYS_ON_CAP}; move detail into skills"
        )
    if sum(len(v) for v in tree.values()) > TREE_CAP:
        errors.append(f"tree exceeds total cap {TREE_CAP}")
    for _name, desc, rel in skills(tree):
        if not frontmatter(tree[rel]):
            errors.append(f"{rel}: missing '---' frontmatter with name/description")
        elif not desc:
            errors.append(
                f"{rel}: frontmatter needs a non-empty 'description' stating when to use it"
            )
        prefix = rel.rsplit("/", 1)[0] + "/scripts/"
        for ref in re.findall(r"scripts/([A-Za-z0-9_.-]+)", tree[rel]):
            if prefix + ref not in tree and "scripts/" + ref not in tree:
                errors.append(f"{rel} references missing script {ref}")
    for rel, text in tree.items():
        if _LEAK.search(text):
            errors.append(f"{rel}: mentions grader/answer-key material; the harness must not")
        if rel.endswith(".py"):
            with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as fh:
                fh.write(text)
            try:
                py_compile.compile(fh.name, doraise=True)
            except py_compile.PyCompileError as exc:
                errors.append(f"{rel}: does not compile: {exc.msg.strip()[:300]}")
            finally:
                Path(fh.name).unlink(missing_ok=True)
    if errors:
        raise ValueError("; ".join(errors))


def system_prompt(tree: Mapping[str, str], substrate: str) -> str:
    parts = [substrate.strip()]
    for rel in ALWAYS_ON:
        body = tree.get(rel, "").strip()
        if body:
            parts.append(f"# {rel}\n\n{body}")
    sk = skills(tree)
    if sk:
        lines = [f"- {n}: {d} (read {HARNESS_MOUNT}/{p} before using)" for n, d, p in sk]
        parts.append("# Available skills\n\n" + "\n".join(lines))
    scripts = sorted(r for r in tree if r.startswith("scripts/"))
    if scripts:
        parts.append("# Helper scripts\n\n" + "\n".join(f"- {HARNESS_MOUNT}/{r}" for r in scripts))
    return "\n\n".join(parts)


def digest(tree: Mapping[str, str]) -> str:
    return hashlib.sha256(
        json.dumps(dict(sorted(tree.items())), ensure_ascii=False).encode()
    ).hexdigest()


def read_dir(root: Path) -> Tree:
    return {
        p.relative_to(root).as_posix(): p.read_text(encoding="utf-8", errors="replace")
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def write_dir(tree: Mapping[str, str], root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for rel, text in tree.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


def diff_summary(base: Mapping[str, str], other: Mapping[str, str]) -> str:
    rows = []
    for rel in sorted(set(base) | set(other)):
        a, b = base.get(rel), other.get(rel)
        if a == b:
            continue
        if a is None:
            rows.append(f"+ {rel} ({len(b or '')} chars)")
        elif b is None:
            rows.append(f"- {rel}")
        else:
            rows.append(f"~ {rel} ({len(a)} -> {len(b)} chars)")
    return "\n".join(rows) or "(no changes)"
