"""Compare sealed Harvey harness trees and inspect direct skill calls in LAB trajectories."""

import argparse
import hashlib
import json
import re
import shlex
from collections import defaultdict
from pathlib import Path

from examples.harvey.lab_executor import _public
from examples.harvey.online.planner import digest
from examples.harvey.paths import store_path
from recurva import Snapshot
from recurva.store import Store

STAGES = (
    ("propose_invariant", "probe_invariant"),
    ("propose_domain", "probe_domain"),
    ("compose", "final"),
)


def direct_script(command, files):
    # Match a single literal invocation. Compound shell programs need separate inspection.
    if not isinstance(command, str) or re.search(r"[;&|<>$`\n()\\*?{}#]", command):
        return None
    try:
        argv = shlex.split(command)
    except ValueError:
        return None
    if not argv:
        return None
    if argv[0] in ("python", "python3", "bash", "sh"):
        argv = argv[1:]
    if not argv:
        return None
    name = argv[0].removeprefix("/workspace/").removeprefix("./")
    if name.startswith("skills/") and name in files:
        return name
    return None


def tool_uses(messages, files):
    pending, uses = {}, []
    for msg in messages:
        if "attempt" in msg or msg.get("role") == "assistant":
            pending.clear()
        if msg.get("role") == "assistant":
            for call in msg.get("tool_calls") or ():
                fn = call.get("function", {})
                try:
                    args = json.loads(fn["arguments"])
                except (KeyError, TypeError, ValueError):
                    continue
                if not isinstance(args, dict) or not call.get("id"):
                    continue
                if fn.get("name") == "bash":
                    name = direct_script(args.get("command"), files)
                    if name:
                        pending[call["id"]] = (name, "script")
                elif fn.get("name") == "read" and isinstance(args.get("file_path"), str):
                    name = args["file_path"].removeprefix("/workspace/").removeprefix("./")
                    if (
                        name in files
                        and name.startswith("skills/")
                        and not {"offset", "limit"} & args.keys()
                    ):
                        pending[call["id"]] = (name, "full_read")
        elif msg.get("role") == "tool":
            match = pending.pop(msg.get("tool_call_id"), None)
            result = msg.get("content")
            if match is None or not isinstance(result, str):
                continue
            name, kind = match
            if kind == "full_read":
                status = "verified" if result == files[name] else "unconfirmed"
            else:
                status = (
                    "error"
                    if result.startswith("Error:") or re.search(r"\(exit code -?\d+\)\s*$", result)
                    else "returned"
                )
            uses.append({"path": name, "kind": kind, "status": status})
    return uses


def fingerprint(text):
    return hashlib.sha256(text.encode()).hexdigest()


def audit(root):
    seal = json.loads((root / "sealed.json").read_text())
    cfg = json.loads((root / "declaration.json").read_text())["config"]
    store = Store(store_path(root))
    traces = defaultdict(list)
    for path in (root / "attempts").glob("*/trajectory.full.json"):
        if not (path.parent / "result.json").is_file():
            continue
        claim = json.loads((path.parent / "actor.json").read_text())["claim"]
        if claim["mode"] == "rollout":
            key = (claim["task_id"], digest(claim["files"]), fingerprint(_public(path.read_text())))
            traces[key].append(path)
    results = []
    seen = set()
    for row in seal["tasks"]:
        tid = row["task_id"]
        pool = row["head"]["snapshots"]
        base = store.read_json(Snapshot.from_json(pool[cfg["h0_ref"]]))
        stages = {}
        for ref in pool.keys() - seen:
            payload = store.read_json(Snapshot.from_json(pool[ref]))
            if payload.get("task_id") == tid and "trajectory" in payload:
                if payload["phase"] in stages:
                    raise ValueError("Multiple retained results for the same task and phase")
                stages[payload["phase"]] = payload
        seen.update(pool)
        for edit, rollout in STAGES:
            if edit not in stages:
                continue
            proposal = stages[edit]
            files = proposal["harness"]
            changed = {
                k: {
                    "old_chars": len(base.get(k, "")),
                    "new_chars": len(files.get(k, "")),
                    "change": "added"
                    if k not in base
                    else "removed"
                    if k not in files
                    else "modified",
                }
                for k in sorted(base.keys() | files.keys())
                if base.get(k) != files.get(k)
            }
            if edit == "compose":
                for name, change in changed.items():
                    change["exact_match_in_proposals"] = [
                        branch
                        for branch in ("propose_invariant", "propose_domain")
                        if branch in stages
                        and stages[branch]["harness"].get(name) == files.get(name)
                    ]
            resident = files["system_prompt.md"] + "".join(
                "\n\n## Skill: " + name.split("/")[1] + "\n\n" + files[name]
                for name in sorted(files)
                if name.startswith("skills/") and name.endswith("/SKILL.md")
            )
            info = {
                "task": tid,
                "edit": edit,
                "rollout": rollout,
                "harness_ref": digest(files),
                "changed_files": changed,
                "edit_attempts": [a["status"] for a in proposal["attempts"].values()],
                "system_prompt_chars": len(files["system_prompt.md"]),
                "system_prompt_with_skill_manuals_chars": len(resident),
                "installed_in_rollout": False,
                "tool_evidence": [],
            }
            if rollout in stages:
                run = stages[rollout]
                if run["harness"] != files:
                    raise ValueError("Rollout differs from its paired proposal")
                matches = traces[tid, digest(files), fingerprint(run["trajectory"])]
                if not matches:
                    raise ValueError(
                        "Cannot match retained rollout to the raw LAB actor trajectory"
                    )
                # Identical normalized trajectories can originate from independent trials.
                # Report only observations on which all matching originals agree.
                observations = [tool_uses(json.loads(path.read_text()), files) for path in matches]
                if any(obs != observations[0] for obs in observations[1:]):
                    raise ValueError("Ambiguous LAB rollout observations")
                info.update(installed_in_rollout=True, tool_evidence=observations[0])
            results.append(info)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    print(json.dumps(audit(parser.parse_args().run), ensure_ascii=False, indent=2))
