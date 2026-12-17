import json
import traceback
import urllib.error
import urllib.request
from io import BytesIO

import pytest

from examples.harvey.key_provider import KeyQuotaProvider, RecoveryQuotaProvider
from examples.harvey.strict_stream_provider import UnknownProviderUsage
from recurva.models import ModelError

PRIVATE = "private-gateway-detail"
USAGE = {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10}
FIRST = {"choices": [{"index": 0, "delta": {"reasoning_content": "why"}}]}
FINISH = {
    "model": "fixture",
    "created": 2,
    "choices": [{"index": 0, "delta": {"content": "answer"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
}
SUMMARY = {"model": "fixture", "created": 3, "choices": [], "usage": USAGE}


def _refusal(code):
    return {"error": {"code": "429", "param": json.dumps({"errorCode": code}), "message": PRIVATE}}


def _stream(*frames, done=True):
    lines = [json.dumps(frame).encode() for frame in frames]
    if done:
        lines.append(b"[DONE]")
    return b"".join(b"data: " + line + b"\r\n\r\n" for line in lines)


class Response(BytesIO):
    def __init__(self, data, content_type, *, length=None):
        super().__init__(data)
        self.headers = {"Content-Type": content_type}
        self.length = length


@pytest.fixture
def gateway(monkeypatch):
    requests, replies = [], []

    class MockGateway:
        def open(self, request, **kwargs):
            requests.append((request.get_method(), request.headers["Authorization"], request.data))
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_: MockGateway())
    monkeypatch.setattr(urllib.request, "urlopen", MockGateway().open)
    return requests, replies


def _provider(cls=RecoveryQuotaProvider):
    return cls(
        model="fixture",
        base_url="https://example.invalid",
        api_key="one",
        api_keys=("one", "two"),
        byte_limit=10000,
        max_attempts=3,
        max_backoff_s=0,
    )


def _http(code, payload, *, length=None):
    body = Response(json.dumps(payload).encode(), "application/json", length=length)
    return urllib.error.HTTPError("https://example.invalid", code, PRIVATE, {}, body)


@pytest.mark.parametrize("done", [True, False])
def test_success_keeps_ordinary_completion_and_usage(gateway, done):
    requests, replies = gateway
    body = _stream(FIRST, FINISH, SUMMARY, done=done)
    replies.extend(Response(body, "text/event-stream") for _ in range(2))
    args = ([{"role": "user", "content": "fixture"}], {"max_tokens": 16})
    recovery = _provider()._chat(*args)
    ordinary = _provider(KeyQuotaProvider)._chat(*args)
    assert (
        recovery.message
        == ordinary.message
        == {
            "role": "assistant",
            "content": "answer",
            "reasoning_content": "why",
        }
    )
    assert recovery.finish_reason == ordinary.finish_reason == "stop"
    assert (
        recovery.usage
        == ordinary.usage
        == {"input_tokens": 8, "output_tokens": 2, "model_calls": 1}
    )
    assert recovery.attempts == ordinary.attempts == 1
    assert requests[0] == requests[1]


def test_explicit_http_and_sse_refusals_rotate_keys_and_record_only_codes(gateway, monkeypatch):
    requests, replies = gateway
    provider = _provider()
    cooldowns = []
    mark = provider._mark_rate_limited

    def track(key, duration):
        cooldowns.append((key, duration))
        mark(key, duration)

    monkeypatch.setattr(provider, "_mark_rate_limited", track)
    monkeypatch.setattr("time.sleep", lambda *_: None)
    replies.extend(
        [
            _http(429, _refusal("TPM_LIMIT_EXCEEDED")),
            Response(
                _stream({"error": {"code": "GLOBAL_CONCURRENT_LIMIT", "message": PRIVATE}}),
                "text/event-stream",
            ),
            Response(_stream(FINISH, SUMMARY), "text/event-stream"),
        ]
    )
    answer = provider._chat([], {})
    assert [request[:2] for request in requests] == [
        ("POST", "Bearer one"),
        ("POST", "Bearer two"),
        ("POST", "Bearer two"),
    ]
    assert len({request[2] for request in requests}) == 1
    assert cooldowns == [("one", 15.0), ("two", 3.0)]
    assert answer.attempts == 3 and len(answer.errors) == 2
    assert answer.errors[0].endswith("HTTP 429: TPM_LIMIT_EXCEEDED")
    assert answer.errors[1].endswith("HTTP 429: GLOBAL_CONCURRENT_LIMIT")
    assert PRIVATE not in str(answer.errors)


@pytest.mark.parametrize("status", [302, 408, 429, 500, 503])
def test_other_http_responses_are_unknown_after_one_post(gateway, status):
    requests, replies = gateway
    payload = _refusal("TPM_LIMIT_EXCEEDED") if status != 429 else {"message": "TPM_LIMIT_EXCEEDED"}
    replies.append(_http(status, payload))
    with pytest.raises(UnknownProviderUsage) as caught:
        _provider()._chat([], {})
    assert caught.value.reason == f"http_{status}"
    assert PRIVATE not in "".join(traceback.format_exception(caught.value))
    assert len(requests) == 1


@pytest.mark.parametrize(
    "reply",
    [
        lambda: _http(429, _refusal("TPM_LIMIT_EXCEEDED"), length=10),
        lambda: _http(429, {**_refusal("TPM_LIMIT_EXCEEDED"), "usage": USAGE}),
        lambda: Response(_stream(FIRST, _refusal("TPM_LIMIT_EXCEEDED")), "text/event-stream"),
        lambda: Response(_stream(_refusal("TPM_LIMIT_EXCEEDED"), FINISH), "text/event-stream"),
        lambda: Response(_stream({"error": {"message": PRIVATE}}), "text/event-stream"),
        lambda: Response(_stream(_refusal("TPM_LIMIT_EXCEEDED")), "text/event-stream", length=10),
        lambda: Response(_stream(FINISH), "text/event-stream"),
        lambda: Response(
            _stream(FINISH, {**SUMMARY, "usage": {**USAGE, "total_tokens": 11}}),
            "text/event-stream",
        ),
        lambda: Response(json.dumps({"choices": [], "usage": USAGE}).encode(), "application/json"),
        lambda: Response(b'data: {"unfinished":' + PRIVATE.encode(), "text/event-stream"),
        lambda: TimeoutError(PRIVATE),
    ],
)
def test_unverified_effect_is_never_reposted(gateway, reply):
    requests, replies = gateway
    replies.append(reply())
    with pytest.raises(UnknownProviderUsage) as caught:
        _provider()._chat([], {})
    assert PRIVATE not in "".join(traceback.format_exception(caught.value))
    assert len(requests) == 1


def test_unknown_after_a_verified_refusal_stops_before_another_post(gateway):
    requests, replies = gateway
    replies.extend(
        [
            _http(429, _refusal("TPM_LIMIT_EXCEEDED")),
            Response(_stream(FINISH), "text/event-stream"),
        ]
    )
    with pytest.raises(UnknownProviderUsage):
        _provider()._chat([], {})
    assert [request[1] for request in requests] == ["Bearer one", "Bearer two"]


def test_exhausted_verified_refusals_keep_sanitized_429(gateway, monkeypatch):
    requests, replies = gateway
    monkeypatch.setattr("time.sleep", lambda *_: None)
    replies.extend(_http(429, _refusal("TPM_LIMIT_EXCEEDED")) for _ in range(3))
    with pytest.raises(ModelError, match=r"^HTTP 429: TPM_LIMIT_EXCEEDED \(after 3 attempts\)$"):
        _provider()._chat([], {})
    assert len(requests) == 3
