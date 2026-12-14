import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from examples.harvey import run_with_key, run_with_strict_stream
from examples.harvey.key_provider import KeyQuotaProvider
from examples.harvey.strict_stream_provider import (
    TRANSPORT,
    StrictStreamProvider,
    UnknownProviderUsage,
)


def _frame(choices, usage=None, **fields):
    return {
        "id": "response-1",
        "model": "fixture-model",
        "object": "chat.completion.chunk",
        "created": 1,
        "choices": choices,
        "usage": usage,
        **fields,
    }


def _choice(finish=None, **delta):
    return {"index": 0, "finish_reason": finish, "delta": delta}


_GOOD_USAGE = {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10}
_FIRST = _frame([_choice(role="assistant", reasoning_content="x")])
_FINISH = _frame(
    [_choice("stop", content="7")],
    {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    created=2,
)
_SUMMARY = _frame([], _GOOD_USAGE, created=3)


def _stream(*frames, done=True):
    events = [json.dumps(frame).encode() for frame in frames]
    if done:
        events.append(b"[DONE]")
    return b"".join(b"data: " + event + b"\r\n\r\n" for event in events)


@pytest.fixture
def gateway(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    requests, replies = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append((json.loads(body), self.headers["Authorization"]))
            status, content_type, data, *length = replies.pop(0)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(length[0] if length else len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requests, replies
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def _provider(url, cls=StrictStreamProvider):
    return cls(
        byte_limit=100_000,
        model="fixture-model",
        base_url=url,
        api_key="fixture-one",
        api_keys=("fixture-one", "fixture-two"),
        max_attempts=3,
        max_backoff_s=0,
        first_byte_timeout_s=2,
        idle_timeout_s=2,
    )


def test_placeholder_and_changing_timestamp_use_only_terminal_usage(gateway):
    url, requests, replies = gateway
    raw = _stream(_FIRST, _FINISH, _SUMMARY).replace(b'"usage": null', b'\r\ndata: "usage": null')
    replies.append((200, "text/event-stream; charset=utf-8", b": ping\r\n\r\n" + raw))
    response = _provider(url)._chat([], {"max_tokens": 16})
    assert response.content == "7" and response.message["reasoning_content"] == "x"
    assert response.finish_reason == "stop" and response.attempts == 1
    assert response.usage == {"input_tokens": 8, "output_tokens": 2, "model_calls": 1}
    assert len(requests) == 1
    assert requests[0][0]["stream_options"] == {"include_usage": True}


@pytest.mark.parametrize("tail", [b"", b"data: [DONE]\r\n"])
def test_clean_eof_after_full_summary(gateway, tail):
    url, requests, replies = gateway
    replies.append((200, "text/event-stream", _stream(_FINISH, _SUMMARY, done=False) + tail))
    assert _provider(url)._chat([], {}).usage["output_tokens"] == 2
    assert len(requests) == 1


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (_stream(_FINISH), "missing_terminal_usage_or_finish"),
        (_stream(_frame([_choice("stop")], _GOOD_USAGE)), "missing_terminal_usage_or_finish"),
        (_stream(_FIRST, _FINISH, _SUMMARY)[:-1], "truncated_sse_line"),
        (_stream(_FIRST, _FINISH, _SUMMARY, done=False)[:-2], "truncated_sse_event"),
        (_stream(_SUMMARY, _FINISH), "invalid_terminal_usage"),
        (
            _stream(_FIRST, _FINISH, _frame([], _GOOD_USAGE, id="response-2")),
            "invalid_stream_envelope",
        ),
        (
            _stream(_FIRST, _FINISH, _frame([], _GOOD_USAGE, model="other")),
            "invalid_stream_envelope",
        ),
        (
            _stream(_FINISH, _frame([], {**_GOOD_USAGE, "total_tokens": 9})),
            "invalid_terminal_usage",
        ),
        (
            _stream(_FINISH, _frame([], {**_GOOD_USAGE, "prompt_tokens": True})),
            "invalid_terminal_usage",
        ),
        (
            _stream(
                _FINISH, _frame([], {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})
            ),
            "invalid_terminal_usage",
        ),
        (
            _stream(_FINISH, _SUMMARY, _frame([], {**_GOOD_USAGE, "cached": 1})),
            "conflicting_terminal_usage",
        ),
        (
            _stream(_FINISH, _SUMMARY, _frame([_choice(content="unexpected")])),
            "unexpected_stream_choice",
        ),
        (_stream(_frame([_choice("tool_calls")]), _SUMMARY), "incomplete_stream_tools"),
        (_stream(_frame([{**_choice(), "index": 1}]), _SUMMARY), "invalid_stream_choice"),
        (_stream(_FINISH, _SUMMARY) + _stream(_SUMMARY), "data_after_stream_end"),
        (b'data: {"choices"', "truncated_sse_line"),
    ],
)
def test_unknown_stream_never_reposts(gateway, raw, reason):
    url, requests, replies = gateway
    replies.extend(
        [
            (200, "text/event-stream", raw),
            (200, "text/event-stream", _stream(_FIRST, _FINISH, _SUMMARY)),
        ]
    )
    with pytest.raises(UnknownProviderUsage) as caught:
        _provider(url)._chat([], {})
    assert caught.value.reason == reason
    assert len(requests) == 1 and len(replies) == 1


def test_truncated_http_body_with_valid_usage_never_reposts(gateway):
    url, requests, replies = gateway
    raw = _stream(_FINISH, _SUMMARY)
    replies.extend(
        [(200, "text/event-stream", raw, len(raw) + 30), (200, "text/event-stream", raw)]
    )
    with pytest.raises(UnknownProviderUsage, match="incomplete_http_body"):
        _provider(url)._chat([], {})
    assert len(requests) == 1 and len(replies) == 1


def test_legacy_provider_reposts_missing_usage(gateway):
    url, requests, replies = gateway
    replies.extend(
        [
            (200, "text/event-stream", _stream(_FINISH)),
            (200, "text/event-stream", _stream(_FIRST, _FINISH, _SUMMARY)),
        ]
    )
    result = _provider(url, KeyQuotaProvider)._chat([], {})
    assert result.attempts == 2 and "Missing or invalid terminal provider usage" in result.errors[0]
    assert len(requests) == 2


def test_only_explicit_admission_rejection_retries_and_rotates(gateway):
    url, requests, replies = gateway
    body = b'{"param":"{\\"errorCode\\":\\"TPM_LIMIT_EXCEEDED\\"}","detail":"private"}'
    replies.extend(
        [
            (429, "application/json", body),
            (200, "text/event-stream", _stream(_FIRST, _FINISH, _SUMMARY)),
        ]
    )
    result = _provider(url)._chat([], {})
    assert result.attempts == 2 and "TPM_LIMIT_EXCEEDED" in result.errors[0]
    assert "private" not in result.errors[0]
    assert [key for _, key in requests] == ["Bearer fixture-one", "Bearer fixture-two"]


def test_admission_rejection_followed_by_unknown_posts_only_twice(gateway):
    url, requests, replies = gateway
    replies.extend(
        [
            (429, "application/json", b'{"param":{"errorCode":"TPM_LIMIT_EXCEEDED"}}'),
            (200, "text/event-stream", _stream(_FINISH)),
            (200, "text/event-stream", _stream(_FINISH, _SUMMARY)),
        ]
    )
    with pytest.raises(UnknownProviderUsage, match="missing_terminal_usage_or_finish"):
        _provider(url)._chat([], {})
    assert len(requests) == 2 and len(replies) == 1


@pytest.mark.parametrize("status", [408, 429, 502])
def test_ambiguous_http_rejection_never_retries(gateway, status):
    url, requests, replies = gateway
    replies.append((status, "application/json", b'{"message":"private"}'))
    with pytest.raises(UnknownProviderUsage, match=f"http_{status}") as caught:
        _provider(url)._chat([], {})
    assert len(requests) == 1 and "private" not in str(caught.value)


def test_next_run_entry_point_does_not_change_legacy_provider(monkeypatch):
    assert run_with_strict_stream._runner().__globals__["KeyQuotaProvider"] is StrictStreamProvider
    assert run_with_key.KeyQuotaProvider is KeyQuotaProvider
    monkeypatch.setattr(
        run_with_strict_stream, "HarveyExperiment", lambda *, execution_identity: execution_identity
    )
    identity = run_with_strict_stream._experiment(
        execution_identity={"operator_sources": {"run_with_key.py": "original"}}
    )
    assert identity["model_transport"] == TRANSPORT
    assert set(identity["operator_sources"]) == {
        "run_with_key.py",
        "run_with_strict_stream.py",
        "strict_stream_provider.py",
    }
