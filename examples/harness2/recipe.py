"""Harness^2 on Recurva: a domain stream runs one adaptation loop per task.

The inner method sees trajectories and deliverables, never the sealed grades.
The outer method carries accepted lessons and harnesses between tasks.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import shutil
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from recurva import (
    BudgetExceeded,
    Candidate,
    Commit,
    Controls,
    EvaluationRecord,
    Experiment,
    InnerLayer,
    LayerDefinition,
    MethodBase,
    NestingPolicy,
    Snapshot,
    TreeValue,
    primary_metric,
    retain_none,
)
from recurva.models import ModelError

from . import harness as H
from . import prompts as P
from . import recursion as R
from . import workbuddy as wb
from .llm import ChatResult, LLMError, Usage
from .rollout import Rollout, execute

# ---------------------------------------------------------------------------
# Model access: the agent loop's ChatClient interface over ctx.sync_model()


class CtxChatClient:
    """ChatClient-compatible adapter: every call is charged live to the run.

    The agent loops (executor, improver, judge) run in worker threads and
    expect ``examples.harness2.llm.ChatClient``; this routes them through the
    layer's declared model resource, so hard budgets stop them mid-session.
    """

    charged_live = True

    def __init__(self, model: Any) -> None:
        self.model = model
        self.total = Usage()

    def chat(
        self,
        messages: Any,
        *,
        tools: Any = None,
        max_tokens: int = 16384,
        temperature: float | None = None,
    ) -> ChatResult:
        kwargs: dict[str, Any] = {"max_tokens": max_tokens}
        if tools:
            kwargs["tools"] = list(tools)
        if temperature is not None:
            kwargs["temperature"] = temperature
        try:
            r = self.model.chat(list(messages), **kwargs)
        except ModelError as exc:
            raise LLMError(str(exc)) from exc
        u = Usage(int(r.usage.get("input_tokens", 0)), int(r.usage.get("output_tokens", 0)), 1)
        self.total = self.total + u
        return ChatResult(
            dict(r.message),
            u,
            r.finish_reason,
            r.latency_s,
            r.model,
            failed_s=float(r.failed_s) + float(r.retry_wait_s),
        )


def ctx_client(ctx: Any, sealed: bool | None = None) -> CtxChatClient:
    return CtxChatClient(ctx.sync_model("default", sealed=sealed))


def _charge_after(ctx: Any, client: Any, source: str, sealed: bool | None = None) -> None:
    """Clients that were not charged per call (e.g. test fakes) report once."""
    if not getattr(client, "charged_live", False):
        ctx.usage(_usage(client), source=source, sealed=sealed)


# ---------------------------------------------------------------------------
# Pluggable side effects (real by default; tests swap in fakes)


@dataclasses.dataclass
class Hooks:
    execute: Callable[..., Rollout] = execute
    run_stage: Callable[..., R.Candidate] = R.run_stage
    select_final: Callable[..., dict[str, Any]] = R.select_final
    reflect: Callable[..., tuple[str, dict[str, str] | None]] = R.reflect
    load_task: Callable[[str], wb.Task] = wb.load_task
    client: Callable[..., Any] = ctx_client  # (ctx, sealed=None) -> ChatClient-like


@dataclasses.dataclass
class Config:
    out: Path
    k: int = 1
    width: int = 2  # concurrent improver sessions inside one Method step
    docker_slots: int = 32  # concurrent rollouts across the experiment
    hooks: Hooks = dataclasses.field(default_factory=Hooks)

    def __post_init__(self) -> None:
        if self.docker_slots < 1:
            raise ValueError("docker_slots must be positive")
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def slots(self) -> asyncio.Semaphore:
        # A resumed experiment may reuse this config in a new asyncio.run().
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._slots = asyncio.Semaphore(self.docker_slots)
            self._loop = loop
        return self._slots


async def held_out_case(
    cfg: Config,
    ctx: Any,
    tree: H.Tree,
    task_id: str,
    *,
    label: str,
    run_dir: Path,
    rep: int | None = None,
) -> dict[str, Any]:
    """Keep a failed rollout local to its case, not the entire evaluation suite."""
    case: dict[str, Any] = {"task": task_id, "reward": None}
    if rep is not None:
        case["rep"] = rep
    executor = cfg.hooks.client(ctx, sealed=True)
    judge = cfg.hooks.client(ctx, sealed=True)
    async with cfg.slots:
        try:
            ro = await asyncio.to_thread(
                cfg.hooks.execute,
                cfg.hooks.load_task(task_id),
                tree,
                label=label,
                run_dir=run_dir,
                client=executor,
                judge=judge,
            )
        except BudgetExceeded:
            raise
        except Exception as exc:
            case["error"] = type(exc).__name__
        else:
            case["reward"] = ro.grade.reward if ro.grade else None
        finally:
            suffix = "_val" if rep is None else ""
            _charge_after(ctx, executor, f"executor{suffix}", sealed=True)
            _charge_after(ctx, judge, f"judge{suffix}", sealed=True)
    return case


# ---------------------------------------------------------------------------
# Rollouts: one execution, two disclosures


class WorkBuddyRollout:
    """Shared execution: run the harness on the task in docker and grade it once.

    X and Y evaluators both read this result (``ctx.execution()``); the
    runtime stores it sealed, so the Method never sees the grade.
    """

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg

    async def execute(self, cand, ctx):
        tree = ctx.read_tree_text(cand.targets["harness"])
        task = self.cfg.hooks.load_task(ctx.params["task_id"])
        run_dir = self.cfg.out / "rollouts" / cand.run_id / cand.name
        executor = self.cfg.hooks.client(ctx)
        judge = self.cfg.hooks.client(ctx, sealed=True)  # grading cost is sealed
        async with self.cfg.slots:
            ro = await asyncio.to_thread(
                self.cfg.hooks.execute,
                task,
                tree,
                label=cand.name,
                run_dir=run_dir,
                client=executor,
                judge=judge,
            )
        _charge_after(ctx, executor, "executor")
        out_dir = ro.run_dir / "output"
        out_files = (
            {
                p.relative_to(out_dir).as_posix(): p.read_bytes()
                for p in out_dir.rglob("*")
                if p.is_file()
            }
            if out_dir.is_dir()
            else {}
        )
        g = ro.grade
        return {
            "label": cand.name,
            "trajectory_md": ro.session.trajectory_md(),
            "deliverables": dict(ro.deliverables),
            "stop_reason": ro.session.stop_reason,
            "turns": ro.session.turns,
            "duration_s": ro.duration_s,
            "delivered": ro.delivered,
            "output": ctx.put_tree(out_files),
            "grade": None
            if g is None
            else {"reward": g.reward, "rule": g.rule_score, "llm": g.llm_score, "status": g.status},
            "judge_usage": {} if getattr(judge, "charged_live", False) else _usage(judge),
        }


def _usage(client: Any) -> dict[str, float]:
    total = getattr(client, "total", None)
    if total is None:
        return {}
    return {
        "input_tokens": total.input_tokens,
        "output_tokens": total.output_tokens,
        "model_calls": total.calls,
    }


class RolloutX:
    """X: what the solver did and produced. No score of any kind."""

    async def evaluate(self, cand, ctx):
        ex = await ctx.execution()
        return EvaluationRecord(
            metrics={
                "delivered": float(ex["delivered"]),
                "turns": float(ex["turns"]),
                "duration_s": float(ex["duration_s"]),
            },
            diagnostics={
                "label": ex["label"],
                "trajectory_md": ex["trajectory_md"],
                "deliverables": ex["deliverables"],
                "stop_reason": ex["stop_reason"],
            },
            artifacts={"output": ex["output"]},
        )


class WorkBuddyY:
    """Y: the sealed benchmark reward of the same execution."""

    async def evaluate(self, cand, ctx):
        ex = await ctx.execution()
        ctx.usage(ex["judge_usage"], source="judge")
        g = ex["grade"]
        if g is None or g["reward"] is None:
            raise RuntimeError(f"grading failed: {g['status'] if g else 'no grade'}")
        return EvaluationRecord(
            metrics={k: g[k] for k in ("reward", "rule", "llm") if g[k] is not None},
            diagnostics={"status": g["status"]},
        )


# ---------------------------------------------------------------------------
# Inner layer: one task, Propose-Probe-Compose


class _Traj:
    """Stands in for agent.Session when only the released trajectory is known."""

    def __init__(self, md: str, stop_reason: str, turns: int) -> None:
        self._md, self.stop_reason, self.turns = md, stop_reason, turns

    def trajectory_md(self, obs_trunc: int = 50_000) -> str:
        return self._md


class TaskPPC(MethodBase):
    """Commit three rounds of candidates, then select and reflect in finalize()."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.labels: dict[str, str] = {}  # candidate id -> label
        self.trees: dict[str, H.Tree] = {}  # label -> harness tree
        self.cands: dict[str, R.Candidate] = {}

    # Checkpointed after every committed Step, so an interrupted task resumes
    # with its candidate bookkeeping intact (improver sessions are not redone).
    def state(self) -> dict[str, Any]:
        return {
            "labels": self.labels,
            "trees": self.trees,
            "cands": {
                lb: {"tree": c.tree, "notes": c.notes, "accepted": c.accepted, "error": c.error}
                for lb, c in self.cands.items()
            },
        }

    def load_state(self, state: dict[str, Any]) -> None:
        self.labels = dict(state["labels"])
        self.trees = {lb: dict(t) for lb, t in state["trees"].items()}
        self.cands = {
            lb: R.Candidate(lb, dict(c["tree"]), c["notes"], "base", c["accepted"], c["error"])
            for lb, c in state["cands"].items()
        }

    def _setup(self, ctx):
        k = int(ctx.params.get("k", self.cfg.k))
        task = self.cfg.hooks.load_task(ctx.params["task_id"])
        base_tree = ctx.read_tree_text(ctx.targets.base("harness"))
        work = self.cfg.out / "work" / ctx.run_id
        rt = R.Runtime(
            client=self.cfg.hooks.client(ctx),
            rollout=_no_rollout,
            work_dir=work,
            width=self.cfg.width,
            log=lambda m: ctx.log(m),
        )
        return k, task, base_tree, work, rt

    async def step(self, ctx):
        """Steps 1-3 each commit candidates: base -> inv/dom -> agg."""
        k, task, base_tree, work, rt = self._setup(ctx)
        try:
            if ctx.step == 1:
                return self._commit(ctx, [(f"base{i}", base_tree, "") for i in range(1, k + 1)])
            rollouts = self._rollouts(ctx, work)
            base_ro = {lb: ro for lb, ro in rollouts.items() if lb.startswith("base")}
            library = R.Library(self._library_dir(ctx, work))
            if ctx.step == 2:
                jobs = [
                    (f"inv{i}", P.propose("INV", task.category, k=k, index=i))
                    for i in range(1, k + 1)
                ]
                jobs += [
                    (f"dom{i}", P.propose("DOM", task.category, k=k, index=i))
                    for i in range(1, k + 1)
                ]
                made = await self._stages(rt, task, jobs, base_tree, base_ro, {}, library, ctx)
            else:
                pool = {
                    lb: (self.cands[lb], ro)
                    for lb, ro in rollouts.items()
                    if lb in self.cands and not lb.startswith("agg")
                }
                jobs = [
                    (f"agg{i}", P.aggregate(task.category, k=k, index=i)) for i in range(1, k + 1)
                ]
                made = await self._stages(rt, task, jobs, base_tree, base_ro, pool, library, ctx)
            return self._commit(ctx, [(c.label, c.tree, c.notes) for c in made])
        finally:
            _charge_after(ctx, rt.client, "improver")

    async def finalize(self, ctx):
        """After every evaluation: blind selection over the finals, then reflection."""
        k, task, base_tree, work, rt = self._setup(ctx)
        try:
            rollouts = self._rollouts(ctx, work)
            base_ro = {lb: ro for lb, ro in rollouts.items() if lb.startswith("base")}
            pool = {
                lb: (self.cands[lb], ro)
                for lb, ro in rollouts.items()
                if lb in self.cands and not lb.startswith("agg")
            }
            finals = {lb: ro for lb, ro in rollouts.items() if lb.startswith("agg")}
            selection = await asyncio.to_thread(self.cfg.hooks.select_final, rt, task, finals, 0)
            chosen = selection["chosen"]
            all_pool = {**pool, **{lb: (self.cands[lb], finals[lb]) for lb in finals}}
            reflection, entry = await asyncio.to_thread(
                self.cfg.hooks.reflect, rt, task, base_tree, base_ro, all_pool, chosen
            )
            adopted_id = next(cid for cid, lb in self.labels.items() if lb == chosen)
            ctx.outputs.update(
                {
                    "task_id": task.task_id,
                    "adopted": adopted_id,
                    "adopted_label": chosen,
                    "adopted_harness": ctx.put_tree(self.trees[chosen]),
                    "library_entry": entry,
                    "selection": {k2: v for k2, v in selection.items() if k2 != "why"},
                    "why": str(selection.get("why", "")),
                    "accepted": {lb: c.accepted for lb, c in self.cands.items()},
                    "labels": dict(self.labels),  # candidate id -> label
                }
            )
            # full text archived as a snapshot; the event carries a preview
            ctx.log("reflection", text=reflection[:4000], full=ctx.put_json(reflection))
            ctx.metric("selection/adopted_is_agg", float(chosen.startswith("agg")))
            ctx.metric("library/lesson_written", float(R.has_experience(entry)))
        finally:
            _charge_after(ctx, rt.client, "improver")

    def _commit(self, ctx, items: list[tuple[str, H.Tree, str]]) -> Commit:
        cands = [
            Candidate({"harness": ctx.put_tree(tree)}, name=label, metadata={"notes": notes[:2000]})
            for label, tree, notes in items
        ]
        for label, tree, _ in items:
            self.trees[label] = tree
            # Always-on text is sent with every call.
            ctx.metric(
                f"harness/{label}/always_on_chars", sum(len(tree.get(r, "")) for r in H.ALWAYS_ON)
            )
            ctx.metric(f"harness/{label}/files", len(tree))
        # candidate ids are assigned at commit: "<run>/s<step>/c<index>"
        for i, (label, _, _) in enumerate(items):
            self.labels[f"{ctx.run_id}/s{ctx.step}/c{i}"] = label
        return Commit(cands)

    def _rollouts(self, ctx, work: Path) -> dict[str, Rollout]:
        out: dict[str, Rollout] = {}
        for v in ctx.views():
            label = self.labels.get(v.candidate_id)
            rec = v.payload.get("rollout")
            if label is None or rec is None:
                continue
            d = rec["diagnostics"]
            run_dir = work / "x" / label
            if run_dir.exists():
                shutil.rmtree(run_dir)
            snap = Snapshot.from_json(rec["artifacts"]["output"])
            ctx.materialize(snap, str(run_dir / "output"))
            out[label] = Rollout(
                label,
                ctx.params["task_id"],
                "",
                _Traj(d["trajectory_md"], d["stop_reason"], int(rec["metrics"]["turns"])),
                dict(d["deliverables"]),
                None,
                float(rec["metrics"]["duration_s"]),
                run_dir,
            )
        return out

    def _library_dir(self, ctx, work: Path) -> Path:
        d = work / "library"
        if d.exists():
            shutil.rmtree(d)
        ctx.materialize(ctx.targets.base("library"), str(d))
        return d

    async def _stages(
        self, rt, task, jobs, base_tree, base_ro, pool, library, ctx=None
    ) -> list[R.Candidate]:
        sem = asyncio.Semaphore(max(1, self.cfg.width))

        async def one(label: str, prompt: str) -> R.Candidate:
            async with sem:
                c = await asyncio.to_thread(
                    self.cfg.hooks.run_stage,
                    rt,
                    task,
                    label,
                    prompt,
                    base_tree,
                    base_ro,
                    pool,
                    library,
                )
            self.cands[label] = c
            return c

        made = list(await asyncio.gather(*(one(lb, p) for lb, p in jobs)))
        if ctx is not None:
            ctx.metric("improver/accepted_rate", sum(c.accepted for c in made) / len(made))
            turns = sum(
                a.get("turns", 0) for c in made for a in (c.session or {}).get("attempts", [])
            )
            ctx.metric("improver/turns", turns)
        return made


def _no_rollout(*_: Any) -> Rollout:
    raise RuntimeError("rollouts are scheduled by the runtime as X evaluations")


# ---------------------------------------------------------------------------
# Outer layer: a domain stream that accumulates the library


def add_to_library(
    files: Mapping[str, str],
    task_id: str,
    harness: Mapping[str, str],
    entry: Mapping[str, str] | None,
    *,
    why: str = "",
    label: str = "",
    domain: str = "",
) -> dict[str, str]:
    """Upstream library rules: only a complete lesson creates an entry."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        H.write_dir(dict(files), root)
        R.Library(root, domain).add(
            task_id, dict(harness), dict(entry) if entry else None, why=why, label=label
        )
        return H.read_dir(root)


def empty_library(domain: str) -> dict[str, str]:
    with tempfile.TemporaryDirectory() as tmp:
        R.Library(Path(tmp), domain).rebuild_index()
        return H.read_dir(Path(tmp))


class DomainStream(MethodBase):
    @staticmethod
    def _library(ctx):
        # Each committed candidate already contains the library before its episode.
        # This also holds after resume, when ctx.outputs has not been restored.
        candidates = ctx.candidates()
        if not candidates:
            return ctx.read_tree_text(ctx.targets.base("library"))
        last = candidates[-1]
        library = ctx.read_tree_text(last.targets["library"])
        view = ctx.views()[-1]
        if view.candidate_id != last.id or view.failed:
            raise RuntimeError(f"Missing or failed episode for {last.metadata['task_id']}")
        d = view.payload["episode"]["diagnostics"]
        if not d.get("library_entry"):
            return library
        return add_to_library(
            library,
            d["task_id"],
            ctx.read_tree_text(Snapshot.from_json(d["adopted_harness"])),
            d["library_entry"],
            why=d.get("why", ""),
            label=d.get("adopted_label", ""),
            domain=ctx.params.get("domain", ""),
        )

    async def step(self, ctx):
        library = self._library(ctx)
        task_id = ctx.params["tasks"][ctx.step - 1]
        ctx.metric("library/entries", sum(rel.endswith("/EXPERIENCE.md") for rel in library))
        ctx.metric("library/chars", sum(len(v) for v in library.values()))
        return Commit(
            [
                Candidate(
                    {"library": ctx.put_tree(library)},
                    name="library",
                    metadata={"task_id": task_id},
                )
            ]
        )

    async def finalize(self, ctx):
        ctx.outputs["library"] = ctx.put_tree(self._library(ctx))


class Episode:
    """Outer trusted evaluator: run the inner improvement process on one task."""

    async def evaluate(self, cand, ctx):
        task_id = cand.metadata["task_id"]
        child = await ctx.children.run(
            "task",
            targets={"library": cand.targets["library"]},
            params={"task_id": task_id},
            label=task_id,
        )
        if child["status"] not in ("completed", "stopped"):
            raise RuntimeError(f"inner run {child.run_id} {child['status']}: {child['error']}")
        out = child["outputs"]
        return EvaluationRecord(
            metrics={"adopted_is_aggregate": float(str(out["adopted_label"]).startswith("agg"))},
            diagnostics={
                "task_id": task_id,
                "child": child.run_id,
                "adopted_label": out["adopted_label"],
                "adopted_harness": out["adopted_harness"].to_json(),
                "library_entry": out["library_entry"],
                "why": out.get("why", ""),
            },
        )


# ---------------------------------------------------------------------------
# Definitions


def checked_plan(
    exp: Experiment, layer: LayerDefinition, *, model: str, resume: bool
) -> LayerDefinition:
    """Check the journal before the runtime can reuse any prior or terminal results."""
    params = {**layer.params, "model": model}
    prior = exp.journal.root(layer.name) if resume else None
    if prior is not None and prior.params != params:
        missing = object()
        changed = sorted(
            k
            for k in params.keys() | prior.params.keys()
            if params.get(k, missing) != prior.params.get(k, missing)
        )
        raise ValueError(
            f"Cannot resume: run parameters differ ({', '.join(changed)}). "
            "Use the original settings or a new --out directory."
        )
    return dataclasses.replace(layer, params=params)


def definitions(cfg: Config, tasks: list[str]) -> LayerDefinition:
    domains = {cfg.hooks.load_task(task_id).category for task_id in tasks}
    if len(domains) != 1:
        raise ValueError("All tasks in a stream must belong to the same category")
    domain = domains.pop()
    library0 = TreeValue(empty_library(domain))
    inner = LayerDefinition(
        name="task",
        goal="Adapt the agent harness for one office task (Harness^2 PPC).",
        targets={"harness": TreeValue(dict(H.SEED)), "library": library0},
        method=lambda: TaskPPC(cfg),
        execute=WorkBuddyRollout(cfg),
        x={"rollout": RolloutX()},
        y={"workbuddy": WorkBuddyY()},
        # No objective_x: Harness^2 has X feedback (trajectories, deliverables) but no
        # Metrics X objective. delivered/turns/duration_s stay as process statistics.
        objective_y=primary_metric("reward"),
        retention=retain_none,  # upstream: no score-based selection anywhere
        controls=Controls(max_steps=3, await_x=True, eval_concurrency=max(2, 2 * cfg.k)),
        params={"k": cfg.k},
        mutation_boundary={
            "library": lambda base, new: None if base == new else "library is read-only"
        },
    )
    return LayerDefinition(
        name="domain",
        goal="Accumulate a library of adopted harnesses and lessons over a task stream.",
        targets={"library": library0},
        method=DomainStream,
        x={"episode": Episode()},
        # No objective_x: the outer layer accumulates; it optimizes no X objective.
        controls=Controls(max_steps=len(tasks), await_x=True, eval_concurrency=1),
        params={
            "tasks": tasks,
            "domain": domain,
            "variant": "default",
            "k": cfg.k,
            "seed_digest": H.digest(H.SEED),
        },
        inner={
            "task": InnerLayer(
                inner,
                NestingPolicy(
                    observe=frozenset({"status", "outputs", "cost"}),
                    mutate=frozenset({"targets", "params"}),
                ),
            )
        },
    )


def summary(result: Any, store_events: Any) -> dict[str, Any]:
    """Report sealed scores without dropping candidates whose evaluation failed.

    ``score`` is the sealed reward of the adopted run, exactly what upstream
    harness2-judge reports. ``base`` and ``oracle_best`` (best sealed reward
    among all candidates) are diagnostics that upstream does not report.
    """
    rewards: dict[str, dict[str, float | None]] = {}
    other: dict[str, dict[str, dict[str, float | None]]] = {}
    names: dict[str, str] = {}
    adopted: dict[str, str] = {}
    task_of: dict[str, str] = {}
    for ev in store_events:
        if ev["type"] == "commit":
            names[ev["candidate"]["id"]] = ev["candidate"]["name"]
        elif ev["type"] == "run.started" and ev["layer"] == "task":
            task_of[ev["run"]] = ev["label"]
        elif ev["type"] in ("eval.finished", "eval.failed") and ev["role"] == "y":
            reward = (
                ev["record"]["metrics"].get("reward") if ev["type"] == "eval.finished" else None
            )
            if ev.get("suite", "workbuddy") == "workbuddy":
                rewards.setdefault(ev["run"], {})[names[ev["candidate"]]] = reward
            else:  # variants: other Y suites (e.g. held-out "val") reported separately
                other.setdefault(ev["run"], {}).setdefault(ev["suite"], {})[
                    names[ev["candidate"]]
                ] = reward
        elif ev["type"] == "run.finished" and ev["layer"] == "task":
            label = (ev.get("outputs") or {}).get("adopted_label")
            if label:
                adopted[ev["run"]] = label
    out = {}
    for run, task in task_of.items():
        rs = rewards.get(run, {})
        score = rs.get(adopted.get(run, ""))
        base = [v for lb, v in rs.items() if lb.startswith("base")]
        suites = other.get(run, {})
        complete = (
            score is not None
            and None not in rs.values()
            and all(
                values.keys() == rs.keys() and None not in values.values()
                for values in suites.values()
            )
        )
        out[task] = {
            "status": "completed" if complete else "incomplete",
            "score": score,
            "rewards": rs,
            "base": max(base) if base and None not in base else None,
            "adopted": adopted.get(run),
            "adopted_reward": score,
            "oracle_best": max(rs.values()) if rs and None not in rs.values() else None,
            **{f"{suite}_rewards": v for suite, v in suites.items()},
        }
    return out


def dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)
