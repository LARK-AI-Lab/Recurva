"""Attach the original LAB Podman actor to Recurva's named solver and improver."""

import asyncio
import hashlib
import json
import os
import re
import uuid
from pathlib import Path

from .author_prompts import aggregate, experience, lab_prompts, propose
from .author_trajectory import editor_messages
from .online.data import ACTOR_FIELDS
from .online.planner import digest
from .online.protocol import evidence_files, parse_experience, validate_execution

# These describe how the pinned OpenCode author prompts map onto the LAB substrate.
LAB_PATHS = """

DEPLOYMENT MAPPING FOR THIS NATIVE LAB PORT:
The editable harness consists of system_prompt.md and skills/**. All supplied
skill manuals are activated in the system prompt; skill scripts are installed
in workspace/skills. This runtime supports no OpenCode plugins, hooks or MCP
configuration. Express changes through the supported system prompt, manuals
and Python scripts. Retain every input harness path. Read the current evidence
and source materials before editing. Do not attempt to grade correctness.
The author's context/* evidence layout is under documents/evidence/context/;
library/* is under documents/evidence/context/library/. The editable input harness is
documents/harness/ (context/harness is an evidence copy). Read both the rollout
trajectories and rendered deliverables; proposal notes and rejection reasons
are part of the evidence. For reflection, use the LAB write tool with the
absolute file path /workspace/output/reflection.md and write the
author's original <edits> and <experience> tags with cue, lesson, evidence and
confidence fields, or NO_ENTRY when no reusable lesson is supported. Do not
change the adopted harness. Other improvement stages must
write the complete resulting harness under output/harness/.
"""


def author_prompt(task, phase):
    profile = lab_prompts(practice_area=task.task_id.split("/")[0], work_type=task.work_type)
    if phase in ("propose_invariant", "propose_domain"):
        body = propose(profile, "INV" if phase == "propose_invariant" else "DOM", "opencode")
    elif phase == "compose":
        body = aggregate(profile, "opencode")
    elif phase == "reflect":
        body = experience(profile)
    else:
        raise ValueError(f"Unexpected Harvey author phase {phase}")
    return body + LAB_PATHS


def _copy_actor_view(task, folder):
    root = task.documents.parent
    for name, sha in task.input_files:
        source = root / name
        if source.is_symlink() or not source.resolve().is_relative_to(root.resolve()):
            raise ValueError("Harvey actor input is outside its public view")
        if name != "task.json" and not name.startswith("documents/"):
            raise ValueError("Unexpected Harvey actor input")
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != sha:
            raise ValueError("Harvey actor input changed")
        if name == "task.json" and set(json.loads(data)) - ACTOR_FIELDS:
            raise ValueError("Harvey actor task contains private fields")
        path = folder / "inputs/tasks" / task.task_id / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def _public(text):
    return re.sub(
        r'/(?:Users|tmp|var|private|home)/[^\s"\)]+',
        "[host-path]",
        text.replace("/workspace", "workspace"),
    )


def _read_reflection(output, *, succeeded):
    # LAB's write tool resolves relative paths inside /workspace/output.
    # Older actors sometimes passed "output/reflection.md" to that tool.
    first_text = None
    for path in (output / "reflection.md", output / "output" / "reflection.md"):
        if output.is_symlink() or path.parent.is_symlink() or path.is_symlink():
            raise ValueError("Invalid LAB reflection path")
        if not path.is_file():
            continue
        text = _public(path.read_text(encoding="utf-8"))
        if first_text is None:
            first_text = text
        if not succeeded:
            return text, {}
        entry = parse_experience(text)
        if entry or any(line.strip() == "NO_ENTRY" for line in text.splitlines()):
            return text, entry
    return first_text or "", {}


def stage_result(plan, files, folder, result, *, renderer=None):
    execution, attempts = validate_execution(result, phase=plan.phase)
    output = folder / "output"
    proposed = (
        result["files"]
        if execution["status"] == "ok" and plan.mode == "improve" and plan.phase != "reflect"
        else {}
    )
    harness = proposed or files
    payload = {
        "phase": plan.phase,
        "task_id": plan.task_id,
        "execution": execution,
        "harness": harness,
        "trajectory": _public((folder / "trajectory.full.json").read_text()),
        "notes": _public(result["notes"]),
        "attempts": {
            str(a["number"]): {**a, "notes": _public(a["notes"]), "error": _public(a["error"])}
            for a in attempts
        },
        "documents": {},
    }
    if renderer is not None and plan.mode == "rollout":
        payload["editor_trajectory"] = _public(renderer.render(folder / "trajectory.full.json"))
    answers = {}
    if plan.mode == "rollout":
        for name, text in result["deliverable_texts"].items():
            path = output / name
            if path.is_symlink() or not path.resolve().is_relative_to(output.resolve()):
                raise ValueError("Invalid LAB deliverable path")
            answers[name] = path.read_bytes()
            payload["documents"][name] = _public(text)
        delivered = execution["status"] == "ok" and bool(answers)
    elif plan.phase == "reflect":
        payload["reflection"], payload["experience"] = _read_reflection(
            output, succeeded=execution["status"] == "ok"
        )
        delivered = bool(payload["experience"])
    else:
        delivered = True
    status = "ok" if execution["status"] == "ok" else "failed"
    if plan.mode == "improve" and plan.phase != "reflect" and not proposed:
        status = "fallback"
    ref = digest(payload)
    return {
        "answer_files": answers,
        "envelope": {
            "plan": json.loads(json.dumps(plan.to_dict())),
            "files": harness,
            "outcome": {
                "task_id": plan.task_id,
                "phase": plan.phase,
                "status": status,
                "operation_key": plan.operation_key,
                "delivered": delivered,
                "outcome_ref": ref,
                "harness_ref": digest(harness),
            },
            "artifacts": {ref: payload},
        },
    }


class LabExecutor:
    def __init__(self, root, backend, task_package, *, renderer=None):
        self.renderer = renderer
        self.compact = renderer is not None and renderer.compact
        self.root = Path(root).resolve()
        self.backend = backend
        self.task_package = Path(task_package).resolve()

    async def __call__(self, plan, task, files, artifacts, ctx):
        backend = self.backend
        folder = self.root / hashlib.sha256(uuid.uuid4().bytes).hexdigest()
        folder.mkdir(parents=True, mode=0o700)
        _copy_actor_view(task, folder)
        role = "solver" if plan.mode == "rollout" else "improver"
        limits = backend["limits"]
        actor = {
            "role": role,
            "task_package": str(self.task_package),
            "lab_source": backend["lab_root"],
            "lab_code_inventory": {
                k: v for k, v in backend["lab_inventory"].items() if not k.startswith("tasks/")
            },
            "claim": {
                "mode": plan.mode,
                "task_id": task.task_id,
                "folder": str(folder),
                "files": files,
                "prompt": author_prompt(task, plan.phase) if role == "improver" else "",
                "evidence": evidence_files(
                    plan, artifacts, author_context=self.renderer is not None, compact=self.compact
                ),
                "config": {
                    "lab_root": str(folder / "inputs"),
                    "image": backend["image"],
                    "podman_machine": backend["podman_machine"],
                    "limits": limits,
                },
            },
        }
        (folder / "actor.json").write_text(json.dumps(actor))
        env = {
            k: os.environ[k]
            for k in ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "SSH_AUTH_SOCK")
            if k in os.environ
        }
        with (folder / "worker.log").open("xb") as log:
            proc = await asyncio.create_subprocess_exec(
                backend["python"],
                "-I",
                "-B",
                str(Path(__file__).with_name("lab_worker.py")),
                str(folder),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=log,
                env=env,
                limit=max(16 * 1024**2, 8 * limits["max_request_bytes"]),
            )
            try:
                while line := await proc.stdout.readline():
                    request = json.loads(line)
                    tools = [{"type": "function", "function": item} for item in request["tools"]]
                    options = {
                        "temperature": 0.0,
                        "max_tokens": limits["max_output_tokens"],
                        "tools": tools,
                    }
                    if backend.get("reasoning_effort"):
                        options["reasoning_effort"] = backend["reasoning_effort"]
                    messages = request["messages"]
                    if self.compact and role == "improver":
                        messages = editor_messages(messages)
                    reply = await ctx.chat(messages, model=role, **options)
                    frame = {
                        "message": dict(reply.message),
                        "input_tokens": int(reply.usage["input_tokens"]),
                        "output_tokens": int(reply.usage["output_tokens"]),
                    }
                    proc.stdin.write(json.dumps(frame).encode() + b"\n")
                    await proc.stdin.drain()
            finally:
                proc.stdin.close()
                # Let the isolated worker finish its current tool and release its own sandbox.
                await proc.stdout.read()
                await proc.wait()
        if proc.returncode:
            raise RuntimeError(
                f"Harvey LAB worker exited {proc.returncode}; inspect {folder / 'worker.log'}"
            )
        return stage_result(
            plan,
            files,
            folder,
            json.loads((folder / "result.json").read_text()),
            renderer=self.renderer,
        )
