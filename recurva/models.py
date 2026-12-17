"""Model resources: a provider protocol and an OpenAI-compatible implementation.

Calls run in a worker thread so the scheduler never blocks; usage is returned
with every response and charged by the calling context (StepContext /
EvalContext) to the owning run's budget and event log.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import math
import os
import random
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class ChatResponse:
    message: Mapping[str, Any]
    usage: Mapping[str, float]
    finish_reason: str | None = None
    model: str | None = None
    latency_s: float = 0.0  # the successful attempt
    attempts: int = 1  # attempts made, including the successful one
    retry_wait_s: float = 0.0  # time spent backing off before succeeding
    failed_s: float = 0.0  # time spent in failed attempts (e.g. a hung request)
    errors: tuple[str, ...] = ()  # one short message per failed attempt

    @property
    def content(self) -> str:
        c = self.message.get("content")
        return c if isinstance(c, str) else ""

    @property
    def tool_calls(self) -> list[Mapping[str, Any]]:
        calls = self.message.get("tool_calls")
        return list(calls) if isinstance(calls, list) else []


@runtime_checkable
class ModelProvider(Protocol):
    name: str

    async def chat(self, messages: Sequence[Mapping[str, Any]], **kwargs: Any) -> ChatResponse: ...


class ModelError(RuntimeError):
    pass


class _StreamUsageError(ValueError):
    """A completed SSE response has ambiguous billing data."""


def load_dotenv(path: str | os.PathLike[str] = ".env") -> None:
    """Populate unset environment variables from a KEY=VALUE file."""
    p = Path(path)
    if not p.is_file():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass
class OpenAIProvider:
    """Chat Completions over HTTP (stdlib only).

    Liveness, not deadlines: by default requests are **streamed**. Until the first
    streamed chunk arrives (connection, queueing and prefill of a long prompt) a
    call may wait ``first_byte_timeout_s``; after that it is only considered stuck
    when no bytes arrive for ``idle_timeout_s``. A long generation that keeps
    streaming is never cut off; a request that goes silent is abandoned and
    retried. With
    ``stream=False`` the server sends nothing until it is done, so
    ``request_timeout_s`` then acts as a total time limit.

    Retryable failures -- transport errors and timeouts, HTTP 408/409/425/429/
    5xx, unparseable or choice-less responses -- are retried up to
    ``max_attempts`` times with exponential backoff and jitter (capped at
    ``max_backoff_s``). Every response reports its attempts, the time lost in
    failed attempts and their errors, so endpoint trouble shows in the log.
    ``price`` optionally maps ``input_tokens``/``output_tokens`` to USD per
    million tokens and adds ``cost_usd`` to usage.
    """

    model: str
    base_url: str
    api_key: str = field(repr=False)
    name: str = "openai"
    stream: bool = True
    first_byte_timeout_s: float = 600.0  # streaming: wait for the first chunk (queue + prefill)
    idle_timeout_s: float = 180.0  # streaming: max silence once chunks are flowing
    request_timeout_s: float = 900.0  # non-streaming: total time per attempt
    max_attempts: int = 6
    max_backoff_s: float = 60.0
    price: Mapping[str, float] = field(default_factory=dict)
    defaults: Mapping[str, Any] = field(default_factory=dict)
    max_concurrency: int = 32
    _slots: asyncio.Semaphore | None = field(default=None, init=False, repr=False, compare=False)
    _slot_loop: asyncio.AbstractEventLoop | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if not self.price:
            return
        rates = dict(self.price)
        for key in ("input_tokens", "output_tokens"):
            rate = rates.get(key)
            if (
                not isinstance(rate, (int, float))
                or isinstance(rate, bool)
                or not math.isfinite(rate)
                or rate < 0
            ):
                raise ValueError(f"price must include a finite non-negative rate for {key}")
        self.price = rates

    @classmethod
    def from_env(cls, model: str, *, prefix: str = "", **kwargs: Any) -> OpenAIProvider:
        """Endpoint from ``{prefix}LLM_BASE_URL`` and ``{prefix}LLM_API_KEY``."""
        if prefix and not prefix.endswith("_"):
            prefix += "_"
        base = os.environ.get(f"{prefix}LLM_BASE_URL")
        key = os.environ.get(f"{prefix}LLM_API_KEY")
        if not base or not key:
            raise ModelError(f"{prefix}LLM_BASE_URL / {prefix}LLM_API_KEY are not set")
        return cls(model=model, base_url=base.rstrip("/"), api_key=key, **kwargs)

    async def chat(self, messages: Sequence[Mapping[str, Any]], **kwargs: Any) -> ChatResponse:
        # One daemon thread per call, bounded by a semaphore:
        # * not the default executor: callers may occupy those threads (agent
        #   loops blocking on SyncModel), which must not starve HTTP calls;
        # * daemon: a hung request never blocks interpreter exit after an
        #   interrupt (executor threads are joined at exit).
        loop = asyncio.get_running_loop()
        if self._slots is None or self._slot_loop is not loop:
            self._slot_loop = loop
            self._slots = asyncio.Semaphore(self.max_concurrency)
        async with self._slots:
            cancelled = threading.Event()
            try:
                resp: ChatResponse = await _in_daemon_thread(
                    self._chat, list(messages), {**self.defaults, **kwargs}, cancelled
                )
                return resp
            except asyncio.CancelledError:
                # A blocking HTTP request may still finish, but never retry it.
                cancelled.set()
                raise

    def _post(self, request: urllib.request.Request, timeout: float) -> dict[str, Any]:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            if "text/event-stream" in (resp.headers.get("Content-Type") or "").lower():
                return read_sse_stream(resp, idle_timeout_s=self.idle_timeout_s)
            payload: dict[str, Any] = json.loads(resp.read().decode("utf-8"))
            return payload

    def _chat(
        self,
        messages: list[Mapping[str, Any]],
        kwargs: dict[str, Any],
        cancelled: threading.Event | None = None,
    ) -> ChatResponse:
        if cancelled is None:
            cancelled = threading.Event()
        body: dict[str, Any] = {"model": self.model, "messages": messages, **kwargs}
        if self.stream:
            body["stream"] = True
            body["stream_options"] = {"include_usage": True}
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        timeout = self.first_byte_timeout_s if self.stream else self.request_timeout_s
        last: Exception | None = None
        waited = failed = 0.0
        errors: list[str] = []
        for attempt in range(1, self.max_attempts + 1):
            started = time.monotonic()
            req = urllib.request.Request(
                f"{self.base_url}/chat/completions",
                data=data,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            try:
                if cancelled.is_set():
                    raise asyncio.CancelledError
                payload = self._post(req, timeout)
            except _StreamUsageError as exc:
                raise ModelError(str(exc)) from exc
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:500]
                last = ModelError(f"HTTP {exc.code}: {detail}")
                if exc.code not in _RETRYABLE_HTTP and exc.code < 500:
                    raise last from exc
            except (
                urllib.error.URLError,
                http.client.HTTPException,  # IncompleteRead, RemoteDisconnected, BadStatusLine
                TimeoutError,
                ConnectionError,
                OSError,
                ValueError,
            ) as exc:
                last = ModelError(f"transport error: {exc!r}")
            else:
                choices = payload.get("choices") or []
                if choices and isinstance(choices[0].get("message"), dict):
                    # Validate both transports after a completion, outside transport
                    # retries. Reposting could duplicate an already billable request.
                    usage = _completion_usage(payload.get("usage"), self.price)
                    return ChatResponse(
                        message=choices[0]["message"],
                        usage=usage,
                        finish_reason=choices[0].get("finish_reason"),
                        model=payload.get("model"),
                        latency_s=time.monotonic() - started,
                        attempts=attempt,
                        retry_wait_s=round(waited, 3),
                        failed_s=round(failed, 3),
                        errors=tuple(errors),
                    )
                last = ModelError(f"no choices in response: {str(payload)[:300]}")
            failed += time.monotonic() - started
            errors.append(f"{time.monotonic() - started:.0f}s {str(last)[:160]}")
            if attempt < self.max_attempts:
                delay = min(self.max_backoff_s, 2.0 * 2 ** (attempt - 1)) * (0.5 + random.random())
                if cancelled.wait(delay):
                    raise asyncio.CancelledError
                waited += delay
        raise ModelError(f"{last} (after {self.max_attempts} attempts)")


def _completion_usage(counts: Any, price: Mapping[str, float]) -> dict[str, float]:
    if not isinstance(counts, dict):
        raise ModelError("completed response has unknown token usage")
    prompt, completion = counts.get("prompt_tokens"), counts.get("completion_tokens")
    if (
        type(prompt) is not int
        or type(completion) is not int
        or prompt < 0
        or completion < 0
        or prompt + completion == 0
    ):
        raise ModelError("completed response has missing or invalid token usage")
    usage = {
        "input_tokens": float(prompt),
        "output_tokens": float(completion),
        "model_calls": 1.0,
    }
    if price:
        usage["cost_usd"] = (
            prompt * price["input_tokens"] + completion * price["output_tokens"]
        ) / 1e6
    return usage


def set_read_timeout(resp: Any, seconds: float) -> None:
    """Change the socket read timeout of an open urllib response (best effort).

    ``http.client`` keeps the socket at ``resp.fp.raw._sock``; if that ever
    changes, the stream simply keeps the (longer) first-byte timeout.
    """
    sock = getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)
    if sock is not None:
        sock.settimeout(seconds)


def read_sse_stream(resp: Any, *, idle_timeout_s: float | None = None) -> dict[str, Any]:
    """Assemble a Chat Completions SSE stream into one non-streaming payload.

    Once the first data line arrives, reads switch to ``idle_timeout_s``.

    Public alongside :func:`set_read_timeout` so a custom provider can reuse the
    stream handling without reimplementing it (see ``examples/harvey/key_provider.py``).
    """
    content: list[str] = []
    reasoning: list[str] = []
    calls: dict[int, dict[str, Any]] = {}
    finish: str | None = None
    usage: dict[str, Any] | None = None
    model: str | None = None
    done = flowing = False
    for raw in resp:
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue  # blank lines, comments / keep-alives
        if not flowing and idle_timeout_s is not None:
            set_read_timeout(resp, idle_timeout_s)
            flowing = True
        chunk = line[5:].strip()
        if chunk == "[DONE]":
            done = True
            break
        try:
            event = json.loads(chunk)
        except json.JSONDecodeError as error:
            if not raw.endswith((b"\r", b"\n")):
                raise http.client.IncompleteRead(raw) from error
            raise
        model = event.get("model") or model
        # Ignore placeholder counts on content chunks. Some gateways include
        # usage with the finish reason, others send a separate final summary.
        finishing = any(c.get("finish_reason") for c in event.get("choices") or [])
        summary = event.get("choices") == [] and finish is not None
        if event.get("usage") is not None and (summary or finishing):
            incoming = event["usage"]
            if not isinstance(incoming, dict):
                raise _StreamUsageError("invalid final stream usage")
            if summary and usage and usage != incoming:
                raise _StreamUsageError("conflicting final stream usage")
            if summary or incoming.get("prompt_tokens") or incoming.get("completion_tokens"):
                usage = incoming
        for choice in event.get("choices") or []:
            delta = choice.get("delta") or {}
            if isinstance(delta.get("content"), str):
                content.append(delta["content"])
            if isinstance(delta.get("reasoning_content"), str):
                reasoning.append(delta["reasoning_content"])
            for tc in delta.get("tool_calls") or []:
                slot = calls.setdefault(
                    int(tc.get("index", len(calls))),
                    {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                )
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["function"]["name"] += fn["name"]
                if fn.get("arguments"):
                    slot["function"]["arguments"] += fn["arguments"]
            finish = choice.get("finish_reason") or finish
    if finish is None and not content and not calls:
        raise ValueError("stream ended without a completion")
    if finish is None and not done:
        raise http.client.IncompleteRead(b"")
    message: dict[str, Any] = {"role": "assistant", "content": "".join(content)}
    if reasoning:
        message["reasoning_content"] = "".join(reasoning)
    if calls:
        message["tool_calls"] = [calls[i] for i in sorted(calls)]
    return {
        "model": model,
        "choices": [{"message": message, "finish_reason": finish}],
        "usage": usage or {},
    }


_RETRYABLE_HTTP = frozenset({408, 409, 425, 429})


async def _in_daemon_thread(fn: Callable[..., Any], *args: Any) -> Any:
    loop = asyncio.get_running_loop()
    future: asyncio.Future[Any] = loop.create_future()

    def deliver(ok: bool, value: Any) -> None:
        if future.done():
            return  # the awaiting task was cancelled
        if ok:
            future.set_result(value)
        else:
            future.set_exception(value)

    def target() -> None:
        try:
            value = fn(*args)
        except BaseException as exc:  # noqa: BLE001 - re-raised in the awaiting task
            ok, value = False, exc
        else:
            ok = True
        try:
            loop.call_soon_threadsafe(deliver, ok, value)
        except RuntimeError:
            if not loop.is_closed():
                raise

    threading.Thread(target=target, name="model-call", daemon=True).start()
    return await future


@dataclass
class FakeProvider:
    """Deterministic provider for tests: ``respond(messages, kwargs) -> content``."""

    respond: Callable[[Sequence[Mapping[str, Any]], Mapping[str, Any]], str | Mapping[str, Any]]
    name: str = "fake"

    async def chat(self, messages: Sequence[Mapping[str, Any]], **kwargs: Any) -> ChatResponse:
        out = self.respond(messages, kwargs)
        message = {"role": "assistant", "content": out} if isinstance(out, str) else dict(out)
        chars = sum(len(str(m.get("content") or "")) for m in messages)
        usage = {
            "input_tokens": float(chars // 4),
            "output_tokens": float(len(str(message)) // 4),
            "model_calls": 1.0,
        }
        return ChatResponse(message=message, usage=usage, finish_reason="stop", model="fake")
