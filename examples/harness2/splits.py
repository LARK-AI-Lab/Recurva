"""Fixed stream / val / test split of WorkBuddy-Bench Office (shared by all A/B groups).

    .venv/bin/python -m examples.harness2.splits --write

* stream (20): the task streams the algorithm works on (its X side).
* val (10):    the inner layer's Y in harness2-plus; P2's outer layer also
               decides with it, so it is not a neutral test set.
* test (20):   final post-hoc evaluation only; never used for any decision.

Stratified by category (Harness^2 keeps one library per category); within a
category, tasks are ordered by difficulty (a seeded shuffle inside each
difficulty level) and dealt to the split with the largest quota deficit, so
every split gets a similar difficulty mix. Stream order inside a category is
sorted by task id, as upstream's default stream order.
"""

from __future__ import annotations

import argparse
import json
import random
from collections import defaultdict
from pathlib import Path

from . import workbuddy as wb

SEED = 0
SPLITS = ("stream", "val", "test")
QUOTAS = {  # category -> (stream, val, test); totals 20 / 10 / 20
    "data-file-ops": (10, 5, 9),
    "doc-ops": (7, 3, 7),
    "automation-workdir": (3, 2, 4),
}
DIFFICULTY = {"easy": 0, "medium": 1, "hard": 2}
PATH = Path(__file__).with_name("splits.json")


def make(seed: int = SEED) -> dict:
    by_cat: dict[str, list[wb.Task]] = defaultdict(list)
    for tid in wb.list_tasks():
        t = wb.load_task(tid)
        by_cat[t.category].append(t)
    if set(by_cat) != set(QUOTAS):
        raise ValueError(f"unexpected categories: {sorted(by_cat)}")
    rng = random.Random(seed)
    out: dict[str, dict[str, list[str]]] = {}
    for cat in sorted(QUOTAS):
        tasks = by_cat[cat]
        quota = dict(zip(SPLITS, QUOTAS[cat], strict=True))
        if sum(quota.values()) != len(tasks):
            raise ValueError(f"{cat}: quotas {quota} do not cover {len(tasks)} tasks")
        levels: dict[int, list[wb.Task]] = defaultdict(list)
        for t in sorted(tasks, key=lambda t: t.task_id):
            levels[DIFFICULTY.get(t.difficulty, 1)].append(t)
        ordered: list[wb.Task] = []
        for lvl in sorted(levels):
            group = levels[lvl]
            rng.shuffle(group)
            ordered += group
        assigned: dict[str, list[str]] = {s: [] for s in SPLITS}
        n = len(ordered)
        for i, t in enumerate(ordered, 1):
            # the split furthest behind its proportional target receives the task
            deficits = {
                s: quota[s] * i / n - len(assigned[s])
                for s in SPLITS
                if len(assigned[s]) < quota[s]
            }
            choice = max(deficits, key=lambda s: deficits[s])
            assigned[choice].append(t.task_id)
        out[cat] = {s: sorted(ids) for s, ids in assigned.items()}
    return {
        "seed": seed,
        "quotas": {c: dict(zip(SPLITS, q, strict=True)) for c, q in QUOTAS.items()},
        "by_category": out,
        **{s: [tid for c in sorted(out) for tid in out[c][s]] for s in SPLITS},
    }


def load() -> dict:
    return json.loads(PATH.read_text(encoding="utf-8"))


def stream(category: str) -> list[str]:
    return list(load()["by_category"][category]["stream"])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true", help=f"write {PATH.name}")
    args = ap.parse_args()
    data = make()
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if args.write:
        PATH.write_text(text, encoding="utf-8")
    difficulty = {t: wb.load_task(t).difficulty for t in wb.list_tasks()}
    for cat, parts in data["by_category"].items():
        for s in SPLITS:
            mix = defaultdict(int)
            for t in parts[s]:
                mix[difficulty[t]] += 1
            print(f"{cat:20s} {s:6s} {len(parts[s]):2d}  {dict(mix)}")
    print({s: len(data[s]) for s in SPLITS})


if __name__ == "__main__":
    main()
