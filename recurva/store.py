"""Experiment storage: content-addressed objects and an append-only event log.

The storage layer (``artifacts`` + ``events`` in the architecture):

* Objects are immutable and content addressed (``sha256:<hex>``). The digest is
  computed once, when an object is written; afterwards the process trusts its
  own store and never re-proves bytes on read.
* Every experiment has one ``events.jsonl``. Each line is a self-describing
  event (run, step, commit, evaluation, feedback, usage, child, retention,
  error ...). The log is the single source for observation and resume.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import rfc8785


def canonical(value: Any) -> bytes:
    """RFC 8785 canonical JSON bytes."""
    return rfc8785.dumps(value)


def digest_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Immutable reference to a stored target value.

    ``kind`` is ``"json"`` (any JSON value) or ``"tree"`` (a file tree: mapping
    of relative POSIX paths to bytes).
    """

    kind: str
    digest: str

    def to_json(self) -> dict[str, str]:
        return {"kind": self.kind, "digest": self.digest}

    @classmethod
    def from_json(cls, value: Mapping[str, str]) -> Snapshot:
        return cls(str(value["kind"]), str(value["digest"]))

    @property
    def short(self) -> str:
        return self.digest.split(":", 1)[-1][:12]


class Store:
    """Filesystem store rooted at one experiment directory.

    Layout::

        <root>/objects/<aa>/<hex>    immutable blobs
        <root>/events.jsonl          append-only event log
    """

    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.root = Path(root)
        self.objects = self.root / "objects"
        self.objects.mkdir(parents=True, exist_ok=True)
        self.events_path = self.root / "events.jsonl"
        self._lock = threading.Lock()
        self._tail: tuple[int, int] | None = None
        self._seq: int | None = None
        self.busy_s = 0.0  # time spent inside store operations (framework overhead)
        self._busy_lock = threading.Lock()

    # -- blobs -------------------------------------------------------------

    def _path(self, digest: str) -> Path:
        hexd = digest.split(":", 1)[1]
        return self.objects / hexd[:2] / hexd

    def put_bytes(self, data: bytes) -> str:
        started = time.perf_counter()
        try:
            return self._put_bytes(data)
        finally:
            self._add_busy(time.perf_counter() - started)

    def _add_busy(self, seconds: float) -> None:
        with self._busy_lock:
            self.busy_s += seconds

    def _put_bytes(self, data: bytes) -> str:
        digest = digest_bytes(data)
        path = self._path(digest)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}")
            tmp.write_bytes(data)
            os.replace(tmp, path)
        return digest

    def get_bytes(self, digest: str) -> bytes:
        started = time.perf_counter()
        try:
            return self._path(digest).read_bytes()
        finally:
            self._add_busy(time.perf_counter() - started)

    def has(self, digest: str) -> bool:
        return self._path(digest).exists()

    # -- typed snapshots ---------------------------------------------------

    def put_json(self, value: Any) -> Snapshot:
        return Snapshot("json", self.put_bytes(canonical(value)))

    def put_tree(self, files: Mapping[str, bytes | str]) -> Snapshot:
        manifest: dict[str, str] = {}
        for rel, data in files.items():
            _check_rel(rel)
            raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
            manifest[rel] = self.put_bytes(raw)
        return Snapshot("tree", self.put_bytes(canonical({"tree": manifest})))

    def read_json(self, snap: Snapshot) -> Any:
        _expect(snap, "json")
        return json.loads(self.get_bytes(snap.digest))

    def tree_manifest(self, snap: Snapshot) -> dict[str, str]:
        _expect(snap, "tree")
        return dict(json.loads(self.get_bytes(snap.digest))["tree"])

    def read_tree(self, snap: Snapshot) -> dict[str, bytes]:
        return {rel: self.get_bytes(d) for rel, d in self.tree_manifest(snap).items()}

    def read_tree_text(self, snap: Snapshot) -> dict[str, str]:
        return {rel: data.decode("utf-8", "replace") for rel, data in self.read_tree(snap).items()}

    def materialize(self, snap: Snapshot, dest: str | os.PathLike[str]) -> Path:
        """Write a tree snapshot to a directory (for executors/evaluators)."""
        out = Path(dest)
        for rel, data in self.read_tree(snap).items():
            p = out / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        return out

    # -- events ------------------------------------------------------------

    def replay(self) -> Iterator[dict[str, Any]]:
        """Refresh the append position while rebuilding a journal before a run."""
        with self._lock:
            yield from self._scan_for_append()

    def _scan_for_append(self) -> Iterator[dict[str, Any]]:
        self._seq = None
        self._tail = None
        last = 0
        for event in self._read_events(scan_tail=True):
            last = int(event["seq"])
            yield event
        self._seq = last

    def _read_events(self, *, scan_tail: bool = False) -> Iterator[dict[str, Any]]:
        if not self.events_path.exists():
            return
        with self.events_path.open("rb") as fh:
            for line in fh:
                if not line.strip():
                    continue
                complete = line.endswith(b"\n")
                try:
                    event = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    if complete:
                        raise
                    # Only a torn final write can be discarded. Readers never repair.
                    if scan_tail:
                        self._tail = fh.tell(), fh.tell() - len(line)
                    break
                if scan_tail and not complete:
                    self._tail = fh.tell(), fh.tell()
                yield event

    def _repair_tail(self) -> None:
        if self._tail is None:
            return
        size, valid = self._tail
        with self.events_path.open("r+b") as fh:
            if fh.seek(0, os.SEEK_END) != size:
                raise RuntimeError("event log changed while recovering its tail")
            if valid < size:
                fh.truncate(valid)
            else:
                fh.write(b"\n")
        self._tail = None

    def emit(self, type_: str, **fields: Any) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            return self._emit(type_, fields)
        finally:
            self._add_busy(time.perf_counter() - started)

    def _emit(self, type_: str, fields: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self._seq is None:
                # Standalone Store users may append without replaying a journal.
                for _ in self._scan_for_append():
                    pass
                assert self._seq is not None
            self._repair_tail()
            self._seq += 1
            # Standalone writers may supply a timestamp, never an event ID or type.
            event = {"t": round(time.time(), 3), **fields, "seq": self._seq, "type": type_}
            line = event_json(event)
            with self.events_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        return event

    def events(self) -> Iterator[dict[str, Any]]:
        yield from self._read_events()


def _check_rel(rel: str) -> None:
    if (
        not rel
        or rel.startswith("/")
        or "\\" in rel
        or any(p in ("", ".", "..") for p in rel.split("/"))
    ):
        raise ValueError(f"invalid tree path: {rel!r}")


def _expect(snap: Snapshot, kind: str) -> None:
    if snap.kind != kind:
        raise ValueError(f"expected a {kind} snapshot, got {snap.kind}")


def event_json(event: Mapping[str, Any]) -> str:
    return json.dumps(event, ensure_ascii=False, default=_json_default)


def _json_default(value: Any) -> Any:
    if isinstance(value, Snapshot):
        return value.to_json()
    if hasattr(value, "to_json"):
        return value.to_json()
    if isinstance(value, (set, frozenset, tuple)):
        return list(value)
    return repr(value)
