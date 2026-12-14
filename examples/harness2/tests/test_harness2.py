"""Harness^2 recipe plumbing with deterministic fakes (no docker, no LLM)."""

from __future__ import annotations

from pathlib import Path
from threading import Event

from examples.harness2 import harness as H
from examples.harness2 import recursion as R
from examples.harness2 import workbuddy as wb
from examples.harness2.agent import Session
from examples.harness2.llm import Usage
from examples.harness2.recipe import Config, Hooks, definitions, summary
from examples.harness2.rollout import Rollout
from recurva import Experiment, Snapshot
from recurva.report import load


class FakeClient:
    def __init__(self, ctx=None, sealed=None) -> None:
        self.total = Usage(100, 10, 1)


def fake_task(task_id: str) -> wb.Task:
    return wb.Task(
        task_id,
        Path("/nonexistent"),
        f"instruction for {task_id}",
        "data-file-ops",
        "easy",
        10.0,
        1,
        512,
    )


def fake_execute(task, tree, *, label, run_dir, client, judge, **_):
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "output").mkdir(exist_ok=True)
    (run_dir / "output" / "result.txt").write_text(f"{task.task_id}:{label}")
    # reward grows with the amount of harness guidance (a stand-in for quality)
    reward = min(1.0, 0.2 + 0.1 * sum(1 for v in tree.values() if v))
    grade = wb.Grade(reward, reward, reward, "ok")
    session = Session(final="done", stop_reason="finish", turns=3)
    return Rollout(
        label,
        task.task_id,
        H.digest(tree),
        session,
        {"output/result.txt": label},
        grade,
        0.01,
        run_dir,
    )


def fake_stage(rt, task, label, job, base_tree, rollouts, pool, library):
    assert all(ro.grade is None for ro in rollouts.values()), "improver must not see grades"
    tree = dict(base_tree)
    tree["guardrails.md"] = f"rule from {label}"
    if label.startswith("agg"):
        tree["systemprompt.md"] = "merged"
        assert pool, "aggregator needs the candidate pool"
    return R.Candidate(label, tree, f"notes {label}", "base", True)


def fake_select(rt, task, finals, seed):
    return {"chosen": sorted(finals)[0], "ids": {}, "why": "fake"}


def fake_reflect(rt, task, base_tree, rollouts, pool, chosen):
    return "reflection", {"cue": f"cue {task.task_id}", "lesson": "l", "evidence": "e"}


def hooks() -> Hooks:
    return Hooks(
        execute=fake_execute,
        run_stage=fake_stage,
        select_final=fake_select,
        reflect=fake_reflect,
        load_task=fake_task,
        client=FakeClient,
    )


async def test_harness2_two_layers(tmp_path: Path):
    cfg = Config(out=tmp_path, k=1, hooks=hooks())
    exp = Experiment(tmp_path / "exp")
    result = await exp.run(definitions(cfg, ["t1", "t2"]))
    assert result.status == "completed"
    runs, roots = load(tmp_path / "exp")
    inner = [r for r in runs.values() if r.layer == "task"]
    assert [r.label for r in inner] == ["t1", "t2"]
    assert all(r.status == "completed" and r.steps == 3 for r in inner)
    s = summary(result, exp.store.events())
    assert s["t1"]["base"] < s["t1"]["adopted_reward"]  # agg adds guidance in the fake
    assert s["t1"]["adopted"] == "agg1"
    # the library carried t1's adopted harness into t2's inner run
    events = list(exp.store.events())
    t2_start = next(e for e in events if e["type"] == "run.started" and e.get("label") == "t2")
    lib = exp.store.read_tree_text(Snapshot.from_json(t2_start["targets"]["library"]))
    assert "harnesses/t1/harness/guardrails.md" in lib and "cue t1" in lib["INDEX.md"]
    # usage was accounted per layer (executor visible, judge sealed)
    assert result.cost["input_tokens"] > 0
    sealed_usage = [e for e in events if e["type"] == "usage" and e["sealed"]]
    assert {e["source"] for e in sealed_usage} == {"judge", "eval:y:workbuddy"}
    visible = {e["source"] for e in events if e["type"] == "usage" and not e["sealed"]}
    assert "executor" in visible and "improver" in visible


async def test_harness2_interrupt_and_resume(tmp_path: Path):
    """Interrupt (from a worker thread) during t2's aggregation rollout, then resume."""
    exp_holder: list[Experiment] = []
    release_rollout = Event()
    seen: list[str] = []

    def interrupting_execute(task, tree, *, label, run_dir, **kw):
        seen.append(f"{task.task_id}:{label}")
        result = fake_execute(task, tree, label=label, run_dir=run_dir, **kw)
        if task.task_id == "t2" and label == "agg1" and exp_holder:
            exp_holder.pop().interrupt()
            # interrupt() schedules cancellation on the event loop. Keep the
            # worker from returning a result until the first run has stopped.
            assert release_rollout.wait(timeout=10)
        return result

    h = hooks()
    h.execute = interrupting_execute
    cfg = Config(out=tmp_path, k=1, hooks=h)
    exp = Experiment(tmp_path / "exp")
    exp_holder.append(exp)
    try:
        first = await exp.run(definitions(cfg, ["t1", "t2"]))
    finally:
        release_rollout.set()
    assert first.status == "cancelled"
    stages_before = len(seen)

    exp2 = Experiment(tmp_path / "exp")
    resumed = await exp2.run(definitions(cfg, ["t1", "t2"]), resume=True)
    assert resumed.status == "completed"
    s = summary(resumed, exp2.store.events())
    assert s["t2"]["adopted"] == "agg1" and s["t2"]["adopted_reward"] is not None
    # the interrupt takes effect while the rollout's thread is running, so its
    # result is never logged: resume executes exactly that rollout again
    assert seen[stages_before:] == ["t2:agg1"]


async def test_recipe_model_calls_are_charged_live(tmp_path: Path):
    """Default hooks.client routes executor/judge/improver calls via ctx models."""
    from examples.harness2.recipe import ctx_client
    from recurva import FakeProvider

    def calling_execute(task, tree, *, label, run_dir, client, judge, **kw):
        client.chat([{"role": "user", "content": "solve"}], max_tokens=5)
        judge.chat([{"role": "user", "content": "grade"}], max_tokens=5)
        return fake_execute(task, tree, label=label, run_dir=run_dir, client=client, judge=judge)

    def calling_stage(rt, task, label, job, base_tree, rollouts, pool, library):
        rt.client.chat([{"role": "user", "content": "improve"}], max_tokens=5)
        return fake_stage(rt, task, label, job, base_tree, rollouts, pool, library)

    h = hooks()
    h.execute, h.run_stage, h.client = calling_execute, calling_stage, ctx_client
    cfg = Config(out=tmp_path, k=1, hooks=h)
    exp = Experiment(tmp_path / "exp", models={"default": FakeProvider(lambda m, k: "ok")})
    result = await exp.run(definitions(cfg, ["t1"]))
    assert result.status == "completed"
    calls = [
        e for e in exp.store.events() if e["type"] == "usage" and e["source"] == "model:default"
    ]
    # 4 rollouts x (executor + judge) + 3 improver stages (inv1, dom1, agg1)
    assert len(calls) == 4 * 2 + 3
    assert sum(e["sealed"] for e in calls) == 4  # judge calls only
    assert not [
        e
        for e in exp.store.events()
        if e["type"] == "usage" and e["source"] in ("executor", "judge", "improver")
    ]


def test_agent_continues_after_length_truncation():
    from examples.harness2 import agent as A
    from examples.harness2.llm import ChatResult

    replies = [
        ChatResult(
            {"role": "assistant", "content": "thinking...", "reasoning_content": "x" * 50},
            Usage(10, 10, 1),
            "length",
            0.1,
        ),
        ChatResult(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "1",
                        "type": "function",
                        "function": {"name": "finish", "arguments": '{"summary": "done"}'},
                    }
                ],
            },
            Usage(10, 10, 1),
            "tool_calls",
            0.1,
        ),
    ]
    seen: list[list[dict]] = []

    class Scripted:
        def chat(self, messages, **kw):
            seen.append([dict(m) for m in messages])
            return replies[len(seen) - 1]

    session = A.run_session(Scripted(), None, system="s", user_prompt="u")  # type: ignore[arg-type]
    assert session.stop_reason == "finish" and session.final == "done"
    assert session.truncations == 1 and session.turns == 2
    second = seen[1]
    assert second[-1]["content"] == A.TRUNCATED  # the model was told to continue
    assert "reasoning_content" not in second[-2]  # truncated reasoning was dropped


def test_agent_asks_again_after_empty_reply():
    """A reasoning-only reply (no text, no tool call) is not taken as the final answer."""
    from examples.harness2 import agent as A
    from examples.harness2.llm import ChatResult

    replies = [
        ChatResult(
            {"role": "assistant", "content": "", "reasoning_content": "x" * 50},
            Usage(10, 10, 1),
            "stop",
            0.1,
        ),
        ChatResult({"role": "assistant", "content": "the answer"}, Usage(10, 10, 1), "stop", 0.1),
    ]
    seen: list[list[dict]] = []

    class Scripted:
        def chat(self, messages, **kw):
            seen.append([dict(m) for m in messages])
            return replies[len(seen) - 1]

    session = A.run_session(Scripted(), None, system="s", user_prompt="u")  # type: ignore[arg-type]
    assert session.final == "the answer" and session.stop_reason == "no_tool_call"
    assert session.empty_replies == 1 and session.turns == 2
    assert seen[1][-1]["content"] == A.EMPTY
    assert "reasoning_content" not in seen[1][-2]


def test_agent_rides_out_endpoint_outage(monkeypatch):
    """A turn whose chat call fails after the client's retries is re-sent, not fatal."""
    from examples.harness2 import agent as A
    from examples.harness2.llm import ChatResult, LLMError

    monkeypatch.setattr(A, "OUTAGE_WAIT_S", (0.0,))
    calls = {"n": 0}

    class Flaky:
        def chat(self, messages, **kw):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise LLMError("HTTP 502 (after 6 attempts)")
            return ChatResult({"role": "assistant", "content": "ok"}, Usage(1, 1, 1), "stop", 0.1)

    session = A.run_session(Flaky(), None, system="s", user_prompt="u")  # type: ignore[arg-type]
    assert session.final == "ok" and session.stop_reason == "no_tool_call"
    assert session.outage_retries == 2 and len(session.outage_errors) == 2


def test_parse_experience_multiline_and_markers():
    yaml_block = """
cue: >-
  A request caps output precision by column class,
  and the harness rounds too late.
lesson: >-
  In guardrails.md, quantise each written cell to its class precision.
evidence: agg1 vs inv1 differ only in that clause
confidence: medium
"""
    e = R.parse_experience(yaml_block)
    assert (
        e["cue"]
        == "A request caps output precision by column class, and the harness rounds too late."
    )
    assert e["lesson"].startswith("In guardrails.md") and e["confidence"] == "medium"
    assert R.has_experience(e)
    # marker-only values are no lesson (what the one-line parser produced)
    assert not R.has_experience({"cue": ">-", "lesson": ">-", "evidence": ">-"})


def test_grader_markers_not_ordinary_words(tmp_path: Path):
    entry = {"cue": "c", "lesson": "there is no rubric in context; verify outputs", "evidence": "e"}
    assert R.Library(tmp_path / "a").add("t1", {"guardrails.md": "x"}, entry, label="agg1")
    leaked = {**entry, "evidence": 'saw "test_pass_rate": 0.9'}
    assert not R.Library(tmp_path / "b").add("t1", {"guardrails.md": "x"}, leaked, label="agg1")
    H.validate({**H.SEED, "guardrails.md": "run the repo's tests/ folder; no rubric exists"})


def test_infra_cutoff_needs_time_limit_and_lost_share(monkeypatch):
    """A rollout cut off by its time limit is rerun only when endpoint failures ate the time."""
    from examples.harness2 import agent as A
    from examples.harness2 import rollout as RO
    from examples.harness2.llm import ChatResult, LLMError

    monkeypatch.setattr(A, "OUTAGE_WAIT_S", (0.0,))
    calls = {"n": 0}

    class Flaky:
        def chat(self, messages, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise LLMError("HTTP 502 (after 6 attempts)")
            return ChatResult(
                {"role": "assistant", "content": "ok"}, Usage(1, 1, 1), "stop", 0.1, failed_s=40.0
            )

    session = A.run_session(Flaky(), None, system="s", user_prompt="u")  # type: ignore[arg-type]
    assert session.lost_s >= 40.0  # failed attempts reported by the client are counted

    s = A.Session()
    s.stop_reason, s.lost_s = "wall_timeout", 600.0
    assert RO.infra_cutoff(s, 1800.0)  # a third of the limit lost to failures
    s.lost_s = 100.0
    assert not RO.infra_cutoff(s, 1800.0)  # a genuinely slow agent keeps its result
    s.stop_reason, s.lost_s = "finish", 1800.0
    assert not RO.infra_cutoff(s, 1800.0)  # finished in time: nothing to redo


def test_missing_output_dir_is_not_an_infra_error():
    from examples.harness2 import workbuddy as wb

    assert wb._missing_path(
        "Error response from daemon: Could not find the file /x/. in container c"
    )
    assert not wb._missing_path("permission denied")


async def test_evaluate_repeats_rollouts_and_averages_per_task(tmp_path: Path, monkeypatch):
    from examples.harness2 import evaluate as E
    from examples.harness2 import splits

    monkeypatch.setattr(
        splits, "load", lambda: {"by_category": {"data-file-ops": {"test": ["a", "b"]}}}
    )
    seen: list[str] = []

    def noisy_execute(task, tree, *, label, run_dir, client, judge, **kw):
        seen.append(f"{task.task_id}/{run_dir.name}")
        ro = fake_execute(task, tree, label=label, run_dir=run_dir, client=client, judge=judge)
        rep = int(label.rsplit("#", 1)[1])
        ro.grade = wb.Grade(0.2 + 0.2 * rep, 0.0, 0.0, "ok")  # rep 0 -> 0.2, rep 1 -> 0.4
        return ro

    h = hooks()
    h.execute = noisy_execute
    entries = [{"name": "base:data-file-ops", "category": "data-file-ops", "harness": dict(H.SEED)}]
    exp = Experiment(tmp_path / "exp")
    result = await exp.run(E.definitions(entries, "test", None, h, tmp_path, 4, repeats=2))
    assert result.status == "completed"
    rec = next(iter(result.y.values()))["test"]
    assert rec.metrics["repeats"] == 2.0 and rec.metrics["graded"] == 4.0
    assert abs(rec.metrics["reward_mean"] - 0.3) < 1e-9  # mean of per-task means
    assert sorted(seen) == ["a/r0", "a/r1", "b/r0", "b/r1"]
    assert E._per_task(rec.cases) == {"a": 0.30000000000000004, "b": 0.30000000000000004} or all(
        abs(v - 0.3) < 1e-9 for v in E._per_task(rec.cases).values()
    )
    assert E._per_rep(rec.cases)["a"] == [0.2, 0.4]
