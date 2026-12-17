"""Per-call model accounting from worker threads."""

from __future__ import annotations

import asyncio
import http.server
import json
import threading
import time
from pathlib import Path

import pytest

from recurva import (
    Budget,
    BudgetExceeded,
    Candidate,
    Commit,
    EvaluationRecord,
    Experiment,
    FakeProvider,
    LayerDefinition,
    Limit,
    MethodBase,
    OpenAIProvider,
    primary_metric,
)

CALLS_MADE: list[int] = []


def agent_loop(model, turns: int) -> str:
    """A blocking agent loop, like examples/harness2/agent.run_session."""
    messages = [{"role": "user", "content": "x" * 400}]
    for i in range(turns):
        resp = model.chat(messages, max_tokens=10)
        CALLS_MADE.append(i)
        messages.append({"role": "assistant", "content": resp.content})
    return "done"


class ThreadedAgentMethod(MethodBase):
    async def step(self, ctx):
        model = ctx.sync_model()
        out = await asyncio.to_thread(agent_loop, model, ctx.params["turns"])
        return Commit([Candidate({"v": ctx.put_json(out)})])


def layer(turns: int, budget: Budget | None = None) -> LayerDefinition:
    return LayerDefinition(
        name="agent",
        targets={"v": ""},
        method=ThreadedAgentMethod,
        params={"turns": turns},
        budget=budget or Budget(),
    )


def fake_models():
    return {"default": FakeProvider(lambda messages, kwargs: "ok")}


async def test_sync_model_charges_every_call(tmp_path: Path):
    CALLS_MADE.clear()
    exp = Experiment(tmp_path, models=fake_models())
    result = await exp.run(layer(turns=5))
    assert result.status == "completed"
    usage = [
        e for e in exp.store.events() if e["type"] == "usage" and e["source"] == "model:default"
    ]
    assert len(usage) == 5 == len(CALLS_MADE)
    assert result.cost["model_calls"] == 5


async def test_hard_budget_stops_threaded_session_mid_way(tmp_path: Path):
    CALLS_MADE.clear()
    # each fake call costs ~100+ input tokens; allow only a few calls
    exp = Experiment(tmp_path, models=fake_models())
    result = await exp.run(layer(turns=50, budget=Budget({"model_calls": Limit(3)})))
    assert result.status == "budget_exhausted"
    assert len(CALLS_MADE) == 3  # the 4th call raised inside the worker thread


class SealingMethod(MethodBase):
    async def step(self, ctx):
        with pytest.raises(PermissionError):
            ctx.usage({"x": 1}, sealed=True)
        with pytest.raises(PermissionError):
            await ctx.chat([], sealed=True)
        return Commit([Candidate({"v": ctx.put_json(1)})])


class LeakyY:
    async def evaluate(self, cand, ctx):
        with pytest.raises(PermissionError):
            ctx.usage({"x": 1}, sealed=False)
        with pytest.raises(PermissionError):
            await ctx.chat([], sealed=False)
        ctx.usage({"judge_tokens": 1})  # default: sealed in a Y context
        return EvaluationRecord(metrics={"s": 1.0})


async def test_sealing_rules(tmp_path: Path):
    calls = []
    exp = Experiment(
        tmp_path, models={"default": FakeProvider(lambda *_: calls.append(1) or "unexpected")}
    )
    defn = LayerDefinition(
        name="seal",
        targets={"v": 0},
        method=SealingMethod,
        y={"y": LeakyY()},
        objective_y=primary_metric("s"),
    )
    result = await exp.run(defn)
    assert result.status == "completed"
    judge = [
        e for e in exp.store.events() if e["type"] == "usage" and "judge_tokens" in e["amounts"]
    ]
    assert not calls
    assert judge and judge[0]["sealed"] is True


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers["Content-Length"])
        json.loads(self.rfile.read(length))
        time.sleep(0.05)
        body = json.dumps(
            {
                "choices": [
                    {"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 1},
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class ManyAgents(MethodBase):
    async def step(self, ctx):
        model = ctx.sync_model()
        await asyncio.gather(*(asyncio.to_thread(agent_loop, model, 3) for _ in range(40)))
        return Commit([Candidate({"v": ctx.put_json(1)})])


async def test_many_threaded_sessions_do_not_deadlock(tmp_path: Path):
    server_cls = type("Server", (http.server.ThreadingHTTPServer,), {"request_queue_size": 256})
    server = server_cls(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        provider = OpenAIProvider(
            model="m",
            base_url=f"http://127.0.0.1:{server.server_port}",
            api_key="k",
            max_attempts=1,
        )
        exp = Experiment(tmp_path, models={"default": provider})
        defn = LayerDefinition(name="many", targets={"v": 0}, method=ManyAgents)
        result = await asyncio.wait_for(exp.run(defn), timeout=60)
        assert result.status == "completed"
        assert result.cost["model_calls"] == 120
    finally:
        server.shutdown()
        server.server_close()


def test_sync_model_refuses_event_loop_thread(tmp_path: Path):
    class Bad(MethodBase):
        async def step(self, ctx):
            ctx.sync_model().chat([{"role": "user", "content": "x"}])
            return Commit([])

    exp = Experiment(tmp_path, models=fake_models())
    result = asyncio.run(exp.run(LayerDefinition(name="bad", targets={"v": 0}, method=Bad)))
    assert result.status == "failed" and "SyncModel blocks" in (result.error or "")


def test_budget_exceeded_is_exported():
    assert issubclass(BudgetExceeded, Exception)


async def test_retries_are_counted_in_usage_events(tmp_path: Path):
    calls = {"n": 0}

    class Flaky(_Handler):
        def do_POST(self):  # noqa: N802
            calls["n"] += 1
            if calls["n"] <= 2:
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(429)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            super().do_POST()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Flaky)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        provider = OpenAIProvider(
            model="m",
            base_url=f"http://127.0.0.1:{server.server_port}",
            api_key="k",
            max_backoff_s=0.01,
        )

        class One(MethodBase):
            async def step(self, ctx):
                await ctx.chat([{"role": "user", "content": "x" * 100}])
                return Commit([])

        exp = Experiment(tmp_path, models={"default": provider})
        result = await exp.run(LayerDefinition(name="retry", targets={"v": 0}, method=One))
        assert result.status == "completed"
        usage = [e for e in exp.store.events() if e["type"] == "usage" and "attempts" in e]
        assert usage[0]["attempts"] == 3 and usage[0]["retry_wait_s"] > 0
    finally:
        server.shutdown()
        server.server_close()


def _sse(chunks: list[dict], pause: float = 0.0):
    class Stream(_Handler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for c in chunks:
                if pause:
                    time.sleep(pause)
                self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")

    return Stream


def _serve(handler):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


STREAM = [
    {"choices": [{"delta": {"role": "assistant", "reasoning_content": "think "}}]},
    {"choices": [{"delta": {"content": "Hello, "}}]},
    {"choices": [{"delta": {"content": "world"}}]},
    {
        "choices": [
            {
                "delta": {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "c1",
                            "function": {"name": "bash", "arguments": '{"comm'},
                        }
                    ]
                }
            }
        ]
    },
    {
        "choices": [
            {"delta": {"tool_calls": [{"index": 0, "function": {"arguments": 'and": "ls"}'}}]}}
        ]
    },
    {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    {"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 7}},
]


async def test_streaming_response_is_assembled():
    server = _serve(_sse(STREAM))
    try:
        p = OpenAIProvider(
            model="m", base_url=f"http://127.0.0.1:{server.server_port}", api_key="k"
        )
        r = await p.chat([{"role": "user", "content": "hi"}])
        assert r.content == "Hello, world"
        assert r.message["reasoning_content"] == "think "
        assert r.tool_calls == [
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "bash", "arguments": '{"command": "ls"}'},
            }
        ]
        assert r.finish_reason == "tool_calls"
        assert r.usage["input_tokens"] == 12 and r.usage["output_tokens"] == 7
    finally:
        server.shutdown()
        server.server_close()


async def test_silent_request_is_abandoned_after_idle_timeout_and_retried():
    calls = {"n": 0}
    ok = _sse(STREAM)

    class HangOnce(ok):
        def do_POST(self):  # noqa: N802
            calls["n"] += 1
            if calls["n"] == 1:
                self.rfile.read(int(self.headers["Content-Length"]))
                time.sleep(3)  # hung: no bytes at all
                return
            super().do_POST()

    server = _serve(HangOnce)
    try:
        p = OpenAIProvider(
            model="m",
            base_url=f"http://127.0.0.1:{server.server_port}",
            api_key="k",
            first_byte_timeout_s=0.5,  # silent before the first byte
            idle_timeout_s=0.5,
            max_backoff_s=0.01,
        )
        started = time.monotonic()
        r = await p.chat([{"role": "user", "content": "hi"}])
        assert time.monotonic() - started < 2.5  # did not wait for the hung request
        assert r.attempts == 2 and 0.4 < r.failed_s < 2.0 and len(r.errors) == 1
    finally:
        server.shutdown()
        server.server_close()


async def test_slow_but_streaming_generation_is_not_cut_off():
    server = _serve(_sse(STREAM, pause=0.3))  # ~2s in total, never silent for 0.5s
    try:
        p = OpenAIProvider(
            model="m",
            base_url=f"http://127.0.0.1:{server.server_port}",
            api_key="k",
            idle_timeout_s=0.5,
        )
        r = await p.chat([{"role": "user", "content": "hi"}])
        assert r.attempts == 1 and r.content == "Hello, world"
    finally:
        server.shutdown()
        server.server_close()


async def test_slow_first_byte_is_allowed_but_mid_stream_silence_is_not():
    calls = {"n": 0}

    class SlowStartThenStall(_Handler):
        def do_POST(self):  # noqa: N802
            calls["n"] += 1
            self.rfile.read(int(self.headers["Content-Length"]))
            time.sleep(1.0)  # queue + prefill: slower than the idle timeout
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(f"data: {json.dumps(STREAM[1])}\n\n".encode())
            self.wfile.flush()
            if calls["n"] == 1:
                time.sleep(2.0)  # then goes silent mid-stream: must be abandoned
                return
            for c in STREAM[2:]:
                self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")

    server = _serve(SlowStartThenStall)
    try:
        p = OpenAIProvider(
            model="m",
            base_url=f"http://127.0.0.1:{server.server_port}",
            api_key="k",
            first_byte_timeout_s=3.0,
            idle_timeout_s=0.5,
            max_backoff_s=0.01,
        )
        r = await p.chat([{"role": "user", "content": "hi"}])
        # attempt 1: slow first byte accepted, then stalled -> abandoned; attempt 2 completes
        assert r.attempts == 2 and r.content == "Hello, world"
        assert len(r.errors) == 1 and 1.0 < r.failed_s < 2.5
    finally:
        server.shutdown()
        server.server_close()


def test_broken_stream_is_retried():
    """A connection dropped mid-stream (http.client.IncompleteRead) is a retryable failure."""
    calls = {"n": 0}
    good = _sse([{"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}, STREAM[-1]])

    class Broken(good):  # type: ignore[valid-type,misc]
        protocol_version = "HTTP/1.1"

        def do_POST(self):  # noqa: N802
            calls["n"] += 1
            if calls["n"] > 1:
                self.protocol_version = "HTTP/1.0"
                return super().do_POST()
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.write(b'400\r\ndata: {"choices"')  # promises 1024 bytes, sends a few
            self.wfile.flush()
            self.close_connection = True

    server = _serve(Broken)
    try:
        provider = OpenAIProvider(
            model="m",
            base_url=f"http://127.0.0.1:{server.server_port}",
            api_key="k",
            max_backoff_s=0.01,
        )
        res = provider._chat([{"role": "user", "content": "x"}], {})
        assert res.message["content"] == "ok" and res.attempts == 2
        assert "IncompleteRead" in res.errors[0]
    finally:
        server.shutdown()
        server.server_close()


def test_from_env_prefix_selects_another_endpoint(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://primary/v1")
    monkeypatch.setenv("LLM_API_KEY", "k1")
    monkeypatch.setenv("BACKUP_LLM_BASE_URL", "http://backup/v1/")
    monkeypatch.setenv("BACKUP_LLM_API_KEY", "k2")
    assert OpenAIProvider.from_env("m").base_url == "http://primary/v1"
    backup = OpenAIProvider.from_env("m", prefix="BACKUP_")
    assert OpenAIProvider.from_env("m", prefix="BACKUP") == backup
    assert backup.base_url == "http://backup/v1" and backup.api_key == "k2"


def test_stream_retries_clean_eof_and_accepts_finish_usage(monkeypatch):
    from io import BytesIO

    replies = iter(
        [
            b'data: {"choices":[{"delta":{"content":"partial"}}]}\n',
            b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}],'
            b'"usage":{"prompt_tokens":4,"completion_tokens":1}}\n',
        ]
    )

    def respond(*args, **kwargs):
        response = BytesIO(next(replies))
        response.headers = {"Content-Type": "Text/Event-Stream; charset=utf-8"}
        return response

    monkeypatch.setattr("urllib.request.urlopen", respond)
    p = OpenAIProvider("m", "http://unused", "k", max_attempts=2, max_backoff_s=0)
    result = p._chat([], {})
    assert result.content == "ok" and result.attempts == 2
    assert "IncompleteRead" in result.errors[0]
    assert result.usage["input_tokens"] == 4


def test_complete_stream_without_usage_is_not_reposted(monkeypatch):
    from io import BytesIO

    from recurva.models import ModelError

    calls = []

    def respond(*args, **kwargs):
        calls.append(1)
        response = BytesIO(b'data: {"choices":[{"delta":{"content":"ok"}}]}\ndata: [DONE]\n')
        response.headers = {"Content-Type": "text/event-stream"}
        return response

    monkeypatch.setattr("urllib.request.urlopen", respond)
    with pytest.raises(ModelError, match="usage"):
        OpenAIProvider("m", "http://unused", "k", max_backoff_s=0)._chat([], {})
    assert len(calls) == 1


def test_provider_can_be_reused_across_event_loops(monkeypatch):
    p = OpenAIProvider("m", "http://unused", "k", max_concurrency=1)
    monkeypatch.setattr(p, "_chat", lambda *_: None)

    async def calls():
        await asyncio.gather(p.chat([]), p.chat([]))

    asyncio.run(calls())
    asyncio.run(calls())


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "usage",
    [
        None,
        {"prompt_tokens": 5},
        {"prompt_tokens": -1, "completion_tokens": 2},
        {"prompt_tokens": 1, "completion_tokens": False},
        {"prompt_tokens": 2, "completion_tokens": 0.5},
        {"prompt_tokens": 0, "completion_tokens": 0},
    ],
)
def test_unknown_completion_usage_never_reposts(monkeypatch, stream, usage):
    from io import BytesIO

    from recurva.models import ModelError

    requests = []

    def respond(*args, **kwargs):
        requests.append(1)
        if stream:
            chunks = [
                {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]},
                {"choices": [], "usage": usage},
            ]
            data = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
            response = BytesIO((data + "data: [DONE]\n\n").encode())
            response.headers = {"Content-Type": "text/event-stream"}
        else:
            payload = {"choices": [{"message": {"content": "ok"}}]}
            if usage is not None:
                payload["usage"] = usage
            response = BytesIO(json.dumps(payload).encode())
            response.headers = {"Content-Type": "application/json"}
        return response

    monkeypatch.setattr("urllib.request.urlopen", respond)
    provider = OpenAIProvider("m", "http://unused", "k", stream=stream, max_backoff_s=0)
    with pytest.raises(ModelError, match="usage"):
        provider._chat([], {})
    assert len(requests) == 1


@pytest.mark.parametrize(
    "rates",
    [
        {"input_tokens": 1},
        {"input_tokens": -1, "output_tokens": 2},
        {"input_tokens": 1, "output_tokens": float("nan")},
        {"input_tokens": 1, "output_tokens": True},
    ],
)
def test_invalid_token_prices_are_rejected(rates):
    with pytest.raises(ValueError, match="price"):
        OpenAIProvider("m", "http://unused", "k", price=rates)


class OneCall(MethodBase):
    async def step(self, ctx):
        await ctx.chat([{"role": "user", "content": "hello"}])
        return Commit([])


async def test_usd_limit_charges_returned_tokens(tmp_path, monkeypatch):
    provider = OpenAIProvider(
        "m", "http://unused", "k", stream=False, price={"input_tokens": 1, "output_tokens": 2}
    )
    monkeypatch.setattr(
        provider,
        "_post",
        lambda *_: {
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 1},
        },
    )
    exp = Experiment(tmp_path, models={"default": provider})
    result = await exp.run(
        LayerDefinition("paid", {}, OneCall, budget=Budget({"cost_usd": Limit(0.1)}))
    )
    assert result.status == "budget_exhausted"
    assert result.cost["cost_usd"] == pytest.approx(1.000002)
    assert result.cost["model_calls"] == 1


async def test_ancestor_dollar_limit_requires_price_before_dispatch(tmp_path, monkeypatch):
    from recurva import InnerLayer

    class Parent(MethodBase):
        async def step(self, ctx):
            child = await ctx.children.run("task")
            ctx.outputs.update(status=child["status"], error=child["error"])
            return Commit([])

    provider = OpenAIProvider("m", "http://unused", "k")
    calls = []
    monkeypatch.setattr(
        provider,
        "_post",
        lambda *_: calls.append(1)
        or {
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 2, "completion_tokens": 1},
        },
    )
    parent = LayerDefinition(
        "parent",
        {},
        Parent,
        budget=Budget({"cost_usd": Limit(1)}),
        inner={"task": InnerLayer(LayerDefinition("child", {}, OneCall))},
    )
    result = await Experiment(tmp_path, models={"default": provider}).run(parent)
    assert calls == []
    assert result.outputs["status"] == "failed"
    assert "price" in result.outputs["error"] and "cost_usd" in result.outputs["error"]


def test_conflicting_terminal_counts_do_not_retry(monkeypatch):
    from io import BytesIO
    from unittest.mock import Mock

    from recurva.models import ModelError

    chunks = [*STREAM, {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 7}}]
    response = BytesIO(b"".join(f"data: {json.dumps(c)}\n".encode() for c in chunks))
    response.headers = {"Content-Type": "text/event-stream"}
    post = Mock(return_value=response)
    monkeypatch.setattr("urllib.request.urlopen", post)
    with pytest.raises(ModelError, match="conflicting"):
        OpenAIProvider("m", "http://unused", "k", max_backoff_s=0)._chat([], {})
    post.assert_called_once()


@pytest.mark.parametrize("sync", [False, True])
@pytest.mark.parametrize("stop", ["interrupt", "wall"])
async def test_interrupt_stops_new_retries_in_model_thread(tmp_path, sync, stop):
    entered, release = threading.Event(), threading.Event()
    workers = []

    class Offline(OpenAIProvider):
        def _post(self, request, timeout):
            workers.append(threading.current_thread())
            entered.set()
            release.wait(5)
            raise TimeoutError("offline")

    class Call(MethodBase):
        async def step(self, ctx):
            if sync:
                await asyncio.to_thread(ctx.sync_model().chat, [])
            else:
                await ctx.chat([])
            return Commit([])

    provider = Offline("test", "http://unused", "k", max_attempts=2, max_backoff_s=0)
    exp = Experiment(tmp_path, models={"default": provider})
    budget = Budget({"wall_seconds": Limit(0.5)}) if stop == "wall" else Budget()
    task = asyncio.create_task(exp.run(LayerDefinition("call", {}, Call, budget=budget)))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        if stop == "interrupt":
            exp.interrupt()
        expected = "budget_exhausted" if stop == "wall" else "cancelled"
        assert (await asyncio.wait_for(task, 3)).status == expected
    finally:
        release.set()
    await asyncio.to_thread(workers[0].join, 3)
    assert not workers[0].is_alive()
    assert len(workers) == 1
