"""Executor rollouts: run a harness tree on one WorkBuddy task, then grade.

``execute`` returns the X-side evidence (trajectory, deliverables) and the
Y-side grade separately.  Harness^2 decision makers only ever receive the
X side; the grade is sealed for reporting/retention.
"""

from __future__ import annotations

import json
import shlex
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import harness as H
from .agent import Session, run_session
from .llm import ChatClient
from .workbuddy import Grade, Sandbox, Task, grade

SUBSTRATE = """\
You are an autonomous office-work agent operating inside a Linux container.
The user's task files are under /workspace (inputs usually in /workspace/input);
write every requested deliverable under /workspace/output unless told otherwise.

Tools: bash (python3 with pandas/openpyxl and common CLI tools are installed),
read_file, write_file, finish. Work step by step, inspect sources before
transforming them, verify deliverables after writing, then call finish with a
short summary of what you produced. Nobody will answer follow-up questions;
make reasonable, explicitly documented assumptions instead.
Harness material (skills, helper scripts) is mounted read-only at /opt/harness.
"""

DELIVERABLE_TEXT_CAP = 40_000


@dataclass
class Rollout:
    label: str
    task_id: str
    harness_digest: str
    session: Session
    deliverables: dict[str, str]  # rel path -> text rendering (X side)
    grade: Grade | None  # sealed Y side
    duration_s: float
    run_dir: Path

    @property
    def delivered(self) -> bool:
        return bool(self.deliverables)

    def summary(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "task_id": self.task_id,
            "harness_digest": self.harness_digest,
            "stop_reason": self.session.stop_reason,
            "turns": self.session.turns,
            "usage": self.session.usage.__dict__,
            "duration_s": round(self.duration_s, 1),
            "deliverables": sorted(self.deliverables),
            "reward": self.grade.reward if self.grade else None,
            "lost_s": round(self.session.lost_s, 1),
            "infra_reruns": self.session.infra_reruns,
        }


_RENDER = r"""
import json, os, sys
root = '/workspace/output'
out = {}
for dp, _, fs in os.walk(root):
    for f in sorted(fs):
        p = os.path.join(dp, f); rel = os.path.relpath(p, '/workspace')
        ext = f.rsplit('.', 1)[-1].lower() if '.' in f else ''
        try:
            if ext in ('xlsx', 'xlsm'):
                import openpyxl
                wb = openpyxl.load_workbook(p, data_only=False)
                parts = []
                for ws in wb.worksheets:
                    parts.append(f'## sheet {ws.title} ({ws.max_row}x{ws.max_column})')
                    for row in ws.iter_rows(max_row=400, values_only=True):
                        parts.append(' | '.join('' if v is None else str(v) for v in row))
                text = '\n'.join(parts)
            elif ext == 'docx':
                import docx
                text = '\n'.join(par.text for par in docx.Document(p).paragraphs)
            elif ext in ('pdf', 'png', 'jpg', 'jpeg', 'zip', 'pptx', 'xmind'):
                text = f'[binary {ext}, {os.path.getsize(p)} bytes]'
            else:
                text = open(p, encoding='utf-8', errors='replace').read()
        except Exception as e:
            text = f'[unreadable: {e!r}]'
        out[rel] = text[:__CAP__]
print(json.dumps(out, ensure_ascii=False))
""".replace("__CAP__", str(DELIVERABLE_TEXT_CAP))


def render_deliverables(sb: Sandbox) -> dict[str, str]:
    r = sb.exec(f"python3 -c {shlex.quote(_RENDER)}", user="root", timeout_s=120)
    try:
        return dict(json.loads(r.output.strip().splitlines()[-1]))
    except (json.JSONDecodeError, IndexError):
        return {}


# A rollout that hits its time limit after losing at least this share of the limit to
# failed model calls (failed attempts, backoff, outage waits) measured the endpoint,
# not the harness: it is run again, at most MAX_INFRA_RERUNS times.
INFRA_LOST_SHARE = 0.25
MAX_INFRA_RERUNS = 2


def infra_cutoff(session: Session, budget_s: float) -> bool:
    return session.stop_reason == "wall_timeout" and session.lost_s >= INFRA_LOST_SHARE * budget_s


def execute(
    task: Task,
    tree: H.Tree,
    *,
    label: str,
    run_dir: Path,
    client: ChatClient,
    judge: ChatClient | None,
    max_turns: int = 80,
    wall_s: float | None = None,
    do_grade: bool = True,
) -> Rollout:
    started = time.monotonic()
    run_dir.mkdir(parents=True, exist_ok=True)
    H.write_dir(tree, run_dir / "harness")
    budget = wall_s or task.agent_timeout_s
    infra_reruns: list[dict[str, Any]] = []
    while True:
        with Sandbox(task) as sb:
            if tree:
                sb.put_tree(
                    {k: v.encode("utf-8") for k, v in tree.items()}, H.HARNESS_MOUNT, owner="root"
                )
                sb.exec(f"chmod -R a+rX {H.HARNESS_MOUNT}", user="root", timeout_s=30)
            session = run_session(
                client,
                sb,
                system=H.system_prompt(tree, SUBSTRATE),
                user_prompt=task.instruction,
                max_turns=max_turns,
                wall_s=budget,
            )
            if infra_cutoff(session, budget) and len(infra_reruns) < MAX_INFRA_RERUNS:
                # The time limit was eaten by endpoint failures, not by the agent: an
                # infrastructure failure. Keep the attempt for inspection and run again.
                keep = run_dir / "infra_attempts" / f"a{len(infra_reruns) + 1}"
                keep.mkdir(parents=True, exist_ok=True)
                (keep / "trajectory.json").write_text(
                    json.dumps(session.to_json(), ensure_ascii=False, indent=1), encoding="utf-8"
                )
                infra_reruns.append(
                    {
                        "turns": session.turns,
                        "duration_s": round(session.duration_s, 1),
                        "lost_s": round(session.lost_s, 1),
                    }
                )
                continue
            deliverables = render_deliverables(sb)
            sb.get_dir("/workspace/output", run_dir / "output")
            g = grade(sb, run_dir, judge) if do_grade else None
            break
    session.infra_reruns = infra_reruns
    ro = Rollout(
        label,
        task.task_id,
        H.digest(tree),
        session,
        deliverables,
        g,
        time.monotonic() - started,
        run_dir,
    )
    (run_dir / "trajectory.json").write_text(
        json.dumps(session.to_json(), ensure_ascii=False, indent=1), encoding="utf-8"
    )
    (run_dir / "rollout.md").write_text(session.trajectory_md(), encoding="utf-8")
    (run_dir / "produced.md").write_text(produced_md(ro), encoding="utf-8")
    (run_dir / "summary.json").write_text(
        json.dumps(ro.summary(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return ro


def produced_md(ro: Rollout) -> str:
    if not ro.deliverables:
        return "(no deliverable files were produced under output/)"
    return "\n\n".join(f"## {rel}\n\n{text}" for rel, text in sorted(ro.deliverables.items()))
