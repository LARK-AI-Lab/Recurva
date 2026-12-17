"""Hierarchical budget ledger, in memory.

Usage charged to a run is added to that run and to every ancestor (subtree
accounting). Each limit is checked independently in its mode:

* hard:    raise BudgetExceeded in the run whose limit was crossed; the runtime
           cancels that run's subtree.
* soft:    emit one warning event, keep running.
* observe: record only.

There are no framework-imposed limits: only what the developer declares.
"""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable, Mapping

from .types import Budget, Limit


class BudgetExceeded(Exception):
    def __init__(self, run_id: str, dimension: str, used: float, limit: float) -> None:
        super().__init__(f"run {run_id}: {dimension} {used:g} exceeds hard limit {limit:g}")
        self.run_id = run_id
        self.dimension = dimension
        self.ancestors: tuple[BudgetExceeded, ...] = ()


class Account:
    def __init__(
        self,
        run_id: str,
        parent: Account | None,
        limits: Mapping[str, Limit],
        warn: Callable[[str, str, float, float], None],
    ) -> None:
        self.run_id = run_id
        self.parent = parent
        self.limits = dict(limits)
        self.self_usage: dict[str, float] = defaultdict(float)
        self.subtree_usage: dict[str, float] = defaultdict(float)
        self.started = time.monotonic()
        self._warned: set[str] = set()
        self._warn = warn

    def child(self, run_id: str, limits: Mapping[str, Limit]) -> Account:
        return Account(run_id, self, limits, self._warn)

    def charge(self, usage: Mapping[str, float], *, own: bool = True) -> None:
        """Add usage here and to every ancestor; enforce limits on the way up.

        Usage is recorded everywhere before any hard limit is raised, so the
        ledger stays complete even when work is stopped.
        """
        node: Account | None = self
        if own:
            for k, v in usage.items():
                self.self_usage[k] += float(v)
        crossed: list[BudgetExceeded] = []
        while node is not None:
            for k, v in usage.items():
                node.subtree_usage[k] += float(v)
            try:
                node.check()
            except BudgetExceeded as exc:
                crossed.append(exc)
            node = node.parent
        if crossed:
            crossed[0].ancestors = tuple(crossed[1:])
            raise crossed[0]

    def check(self) -> None:
        wall = time.monotonic() - self.started
        for dim, limit in self.limits.items():
            used = wall if dim == "wall_seconds" else self.subtree_usage.get(dim, 0.0)
            if used <= limit.amount:
                continue
            if limit.mode == "hard":
                raise BudgetExceeded(self.run_id, dim, used, limit.amount)
            if limit.mode == "soft" and dim not in self._warned:
                self._warned.add(dim)
                self._warn(self.run_id, dim, used, limit.amount)

    def has_hard_limit(self, dimension: str) -> bool:
        """Check all budgets charged by this run, including its ancestors."""
        node: Account | None = self
        while node is not None:
            limit = node.limits.get(dimension)
            if limit is not None and limit.mode == "hard":
                return True
            node = node.parent
        return False

    def remaining(self) -> dict[str, float]:
        now = time.monotonic()
        out: dict[str, float] = {}
        node: Account | None = self
        while node is not None:
            wall = now - node.started
            for dim, limit in node.limits.items():
                used = wall if dim == "wall_seconds" else node.subtree_usage.get(dim, 0.0)
                left = limit.amount - used
                out[dim] = min(out.get(dim, left), left)
            node = node.parent
        return out

    def snapshot(self) -> dict[str, dict[str, float]]:
        return {"self": dict(self.self_usage), "subtree": dict(self.subtree_usage)}


def merge_limits(*budgets: Budget | None) -> dict[str, Limit]:
    """Later budgets override earlier ones per dimension."""
    out: dict[str, Limit] = {}
    for b in budgets:
        if b is not None:
            out.update(b.limits)
    return out
