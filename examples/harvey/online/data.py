"""Read exact fixed-split actor views without exposing private rubric fields."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from .planner import LAB_COMMIT, task_name

ACTOR_FIELDS = {"title", "work_type", "tags", "instructions", "deliverables"}


def file_digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_split(path):
    value = json.loads(Path(path).read_text())
    if value.get("source_commit") != LAB_COMMIT or value.get("counts") != {"test": 100, "dev": 24}:
        raise ValueError("fixed LAB split identity changed")
    for group, count in (("test", 100), ("dev", 24)):
        ids = value.get(group)
        if not isinstance(ids, list) or len(ids) != count or len(set(ids)) != count:
            raise ValueError("fixed LAB split membership changed")
        for task in ids:
            task_name(task)
    if set(value["test"]) & set(value["dev"]):
        raise ValueError("test/dev overlap")
    return value


@dataclass(frozen=True)
class ActorTask:
    task_id: str
    split: str
    title: str
    instructions: str
    deliverables: tuple[str, ...]
    documents: Path
    input_files: tuple[tuple[str, str], ...]
    work_type: str = ""


def load_actor_task(preparation_root, task_id, *, split, split_lock, readiness_digest):
    """Bind selected actor data to the frozen readiness file and exact file set."""
    root = Path(preparation_root).resolve()
    fixed = load_split(split_lock)
    task_name(task_id)
    if split not in ("test", "dev") or task_id not in fixed[split]:
        raise ValueError("task is outside the declared split")
    readiness_path = root / "data-readiness.json"
    if readiness_path.is_symlink() or file_digest(readiness_path) != readiness_digest:
        raise ValueError("readiness inventory identity changed")
    readiness = json.loads(readiness_path.read_text())
    if readiness.get("lab_commit") != LAB_COMMIT:
        raise ValueError("readiness LAB version changed")
    matches = [t for t in readiness["tasks"] if t["id"] == task_id and t["split"] == split]
    if len(matches) != 1 or matches[0].get("ready") is not True:
        raise ValueError("task payload is not ready")
    expected = {f["path"]: f["sha256"] for f in matches[0]["actor_files"]}
    view = root / "actor-inputs" / split / task_id
    if view.is_symlink() or not view.is_dir() or not view.resolve().is_relative_to(root):
        raise ValueError("actor view is missing or linked")
    actual = {}
    for path in view.rglob("*"):
        if path.is_symlink() or not path.resolve().is_relative_to(view.resolve()):
            raise ValueError("actor view contains a linked input")
        if path.is_file():
            actual[path.relative_to(view).as_posix()] = file_digest(path)
    if actual != expected:
        raise ValueError("actor file inventory changed")
    task = json.loads((view / "task.json").read_text())
    if (
        set(task) - ACTOR_FIELDS
        or not isinstance(task.get("instructions"), str)
        or not task["instructions"]
    ):
        raise ValueError("actor task contains private fields or invalid instructions")
    deliverables = task.get("deliverables")
    if not isinstance(deliverables, dict) or not deliverables:
        raise ValueError("actor deliverables missing")
    for name in deliverables.values():
        path = Path(name)
        if (
            not isinstance(name, str)
            or path.is_absolute()
            or ".." in path.parts
            or str(path) != name
        ):
            raise ValueError("unsafe deliverable name")
    documents = view / "documents"
    if not documents.is_dir() or not any(k.startswith("documents/") for k in actual):
        raise ValueError("actor task documents missing")
    return ActorTask(
        task_id,
        split,
        str(task.get("title", task_id)),
        task["instructions"],
        tuple(deliverables.values()),
        documents,
        tuple(sorted(actual.items())),
        str(task.get("work_type", "")),
    )
