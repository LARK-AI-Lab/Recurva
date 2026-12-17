"""Export paired final answers for offline LAB grading."""

import json
import re
from pathlib import Path

from examples.harvey.author_trajectory import COMPACT_FORMAT
from examples.harvey.online.planner import digest
from examples.harvey.paths import store_path
from recurva import Snapshot
from recurva.store import Store

PAIRED_ARMS = ("base", "h2-rear-k1")
VERSION_FIELDS = ("source", "operator_sources")
SHA256 = re.compile(r"[0-9a-f]{64}")
MODEL_RESOURCES = {"solver": "solver", "improver": "improver"}


class NoSharedExecutionVersion(ValueError):
    def __init__(self, cohort, arm_versions):
        super().__init__(f"Harvey comparison arms have no shared execution version for {cohort}")
        self.arm_versions = arm_versions


def collect(specs, cohorts, arms=PAIRED_ARMS, *, allow_reused_base=False):
    """Check every declared arm before handing any answers to the grader."""
    return _collect(specs, cohorts, arms, allow_reused_base=allow_reused_base)[0]


def collect_with_versions(specs, cohorts):
    """Collect matched compact answers with recorded execution versions for each arm."""
    return _collect(specs, cohorts, PAIRED_ARMS, check_versions=True)


def _version(identity, run):
    source, operators = (identity.get(field) for field in VERSION_FIELDS)
    if (
        not isinstance(source, str)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", source)
        or not isinstance(operators, dict)
        or not {"run_with_key.py", "key_provider.py"} <= operators.keys()
        or any(not isinstance(h, str) or not SHA256.fullmatch(h) for h in operators.values())
    ):
        raise ValueError(f"Invalid Harvey execution version for {run}")
    return {"source": source, "operator_sources": operators}


def _resume_versions(root, declared, worked_resumes):
    path = root / "transport-resumes.jsonl"
    try:
        records = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    # The launch records have no session IDs. Corroborate them with work in the
    # event journal before using them as domain-level evidence.
    if len(records) > worked_resumes:
        raise ValueError(f"Harvey execution version has no recorded working resume for {root}")

    versions = []
    for line in records:
        patch = json.loads(line)
        if (
            not isinstance(patch, dict)
            or not patch
            or not patch.keys() <= declared.keys()
            or any(value == declared[key] for key, value in patch.items())
        ):
            raise ValueError(f"Invalid Harvey resume version for {root}")
        # Each record is a delta from the immutable declaration, including after a prior resume.
        versions.append(_version(declared | patch, root))
    return versions


def _compact_settings(identity, spec, root):
    limits = identity.get("editor_context_limits_bytes")
    endpoint = identity.get("endpoint")
    max_request = spec["backend"]["limits"].get("max_request_bytes")
    if (
        identity.get("trajectory_format") != COMPACT_FORMAT
        or "recovered_base" in identity
        or not isinstance(endpoint, str)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", endpoint)
        or not isinstance(limits, dict)
        or limits.keys() != {"history", "request", "rollout", "tool"}
        or any(type(value) is not int or value <= 0 for value in limits.values())
        or type(max_request) is not int
        or limits["request"] > max_request
    ):
        raise ValueError(f"Expected valid compact Harvey execution settings for {root}")
    settings = {
        name: value
        for name, value in identity.items()
        if name not in (*VERSION_FIELDS, "spec_digest")
    }
    return (digest(settings), digest(spec["h0"]), digest(spec["backend"]))


def _online_work(events, root):
    pending = None
    worked_initial, worked_resumes = False, 0
    last = None
    for event in events:
        kind = event["type"]
        if kind == "experiment.resumed" and event.get("already_finished") is True:
            continue
        last = event
        if kind in {"experiment.started", "experiment.resumed"}:
            # Recurva records provider resource names here. The immutable spec binds model IDs.
            if event.get("models") != MODEL_RESOURCES:
                raise ValueError(f"Unexpected Harvey model resources for {root}")
            pending = kind
        elif pending and kind in {"execution.finished", "eval.finished"}:
            worked_initial |= pending == "experiment.started"
            worked_resumes += pending == "experiment.resumed"
            pending = None
        elif kind == "experiment.finished":
            pending = None
    if last is None or last["type"] != "experiment.finished" or last["status"] != "completed":
        raise ValueError(f"Harvey online arm is incomplete for {root}")
    return worked_initial, worked_resumes


def _worked_versions(arm):
    versions = arm["resumed"]
    if arm["declared_worked"]:
        versions = [arm["declared"], *versions]
    return {digest(version): version for version in versions}


def _collect(specs, cohorts, arms, *, allow_reused_base=False, check_versions=False):
    if not cohorts:
        raise ValueError("At least one Harvey cohort is required")
    entries = []
    shared = None
    provenance = {}
    comparison_versions = set()
    for cohort, cohort_root in cohorts.items():
        order = None
        arm_versions = {}
        for arm in arms:
            root = cohort_root / arm
            spec = json.loads((specs / cohort / f"{cohort}-{arm}.spec.json").read_text())
            decl = json.loads((root / "declaration.json").read_text())
            seal = json.loads((root / "sealed.json").read_text())
            if decl["config"] != spec["stream"] or decl["execution"]["spec_digest"] != digest(spec):
                raise ValueError("Sealed cohort differs from its fixed spec")
            identity = decl["execution"]
            # Historical runs can have identical declarations despite a source change on resume.
            changes = root / "transport-resumes.jsonl"
            if not check_versions and changes.is_file() and changes.read_bytes().strip():
                raise ValueError(
                    f"Harvey comparison arms used different execution settings on resume: {root}"
                )
            if check_versions:
                key = _compact_settings(identity, spec, root)
            elif allow_reused_base:
                key = (
                    identity["endpoint"],
                    digest(spec["h0"]),
                    spec["backend"]["image"],
                    spec["backend"]["solver_model"],
                    spec["backend"]["judge_model"],
                    digest(spec["backend"]["limits"]),
                )
            else:
                key = (
                    identity["source"],
                    identity.get("model_transport", "legacy"),
                    # Runs recorded before the recovery helpers were dropped list
                    # recover_base.py here; ignore it so they still compare equal.
                    digest(
                        {
                            k: v
                            for k, v in identity.get("operator_sources", {}).items()
                            if k != "recover_base.py"
                        }
                    ),
                    identity["endpoint"],
                    identity.get("trajectory_format", "raw-lab-messages/v1"),
                    digest(identity.get("editor_context_limits_bytes", {})),
                    digest(spec["h0"]),
                    spec["backend"]["image"],
                    spec["backend"]["solver_model"],
                    spec["backend"]["improver_model"],
                    spec["backend"]["judge_model"],
                    digest(spec["backend"]["limits"]),
                )
            if shared is not None and key != shared:
                raise ValueError("Harvey comparison arms used different execution settings")
            shared = key
            tids = [r["task_id"] for r in seal["tasks"]]
            if tids != spec["stream"]["task_ids"] or (order is not None and tids != order):
                raise ValueError("Harvey comparison task order differs")
            order = tids
            store = Store(store_path(root))
            if check_versions:
                declared = _version(identity, root)
                worked_initial, worked_resumes = _online_work(store.events(), root)
                arm_versions[arm] = {
                    "declared": declared,
                    "declared_worked": worked_initial,
                    "resumed": _resume_versions(root, declared, worked_resumes),
                }
            else:
                terminal = [e for e in store.events() if e["type"] == "experiment.finished"]
                if not terminal or terminal[-1]["status"] != "completed":
                    raise ValueError("Harvey online arm is incomplete")
            failed, adopted = set(seal["failed_tasks"]), {r["task_id"] for r in seal["adopted"]}
            if failed & adopted or failed | adopted != set(tids):
                raise ValueError("Harvey sealed denominator differs")
            for row in seal["tasks"]:
                tid, tree = row["task_id"], row["answer"]
                if (tree is None) != (tid in failed):
                    raise ValueError("Harvey final answer is inconsistent with adoption")
                entries.append(
                    {
                        "cohort": cohort,
                        "arm": arm,
                        "task": tid,
                        "run": str(root.resolve()),
                        "answer": tree,
                    }
                )
        if check_versions:
            base, h2 = (_worked_versions(arm_versions[arm]) for arm in PAIRED_ARMS)
            shared_versions = [version for identity, version in base.items() if identity in h2]
            if not shared_versions:
                raise NoSharedExecutionVersion(cohort, arm_versions)
            area_versions = base.keys() | h2.keys()
            comparison_versions.update(area_versions)
            provenance[cohort] = {
                "mixed_versions": len(area_versions) > 1,
                "shared_versions": shared_versions,
                "arms": arm_versions,
            }
    return entries, {"mixed_versions": len(comparison_versions) > 1, "areas": provenance}


def materialize(entry, target):
    if entry["answer"] is None:
        return
    store = Store(store_path(Path(entry["run"])))
    files = store.read_tree(Snapshot.from_json(entry["answer"]))
    if not files:
        raise ValueError("Empty adopted answer")
    for name, data in files.items():
        path = target / "output" / name
        if not path.resolve().is_relative_to((target / "output").resolve()):
            raise ValueError("Invalid answer path")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as output:
            output.write(data)
