"""Minimal OpenAI-compatible chat client (stdlib only).

The client is deliberately small: one blocking ``chat`` call with bounded
retries, returning the assistant message plus token usage.  It reads the
endpoint from ``LLM_BASE_URL``/``LLM_API_KEY`` (optionally loaded from a
``.env`` file) and never logs the key.
"""

from __future__ import annotations

import json
import os
import random
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def load_dotenv(path: str | os.PathLike[str] = ".env") -> None:
    """Populate missing environment variables from a simple KEY=VALUE file."""
    p = Path(path)
    if not p.is_file():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.calls + other.calls,
        )


@dataclass(frozen=True)
class ChatResult:
    message: dict[str, Any]
    usage: Usage
    finish_reason: str | None
    latency_s: float
    raw_model: str | None = None
    failed_s: float = 0.0  # time lost to failed attempts and backoff before this reply

    @property
    def content(self) -> str:
        content = self.message.get("content")
        return content if isinstance(content, str) else ""

    @property
    def tool_calls(self) -> list[dict[str, Any]]:
        calls = self.message.get("tool_calls")
        return list(calls) if isinstance(calls, list) else []


def endpoint_prefix() -> str:
    """Env-var prefix of the model endpoint: H2_ENDPOINT=backup -> "BACKUP_"; default ""."""
    name = os.environ.get("H2_ENDPOINT", "").strip()
    return f"{name.upper()}_" if name and name != "primary" else ""


class LLMError(RuntimeError):
    pass


def configured_model() -> str:
    model = os.environ.get("H2_MODEL", "").strip()
    if not model:
        raise LLMError("Set H2_MODEL to a model supported by your endpoint")
    return model


@dataclass
class ChatClient:
    base_url: str
    api_key: str
    model: str
    timeout_s: float = 600.0
    max_attempts: int = 6
    total: Usage = field(default_factory=Usage)

    @classmethod
    def from_env(cls, model: str | None = None, **kwargs: Any) -> ChatClient:
        base = os.environ.get("LLM_BASE_URL")
        key = os.environ.get("LLM_API_KEY")
        if not base or not key:
            raise LLMError("LLM_BASE_URL / LLM_API_KEY are not set")
        return cls(base.rstrip("/"), key, model or configured_model(), **kwargs)

    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        tools: Sequence[Mapping[str, Any]] | None = None,
        max_tokens: int = 16384,
        temperature: float | None = None,
    ) -> ChatResult:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": list(messages),
            "max_tokens": max_tokens,
        }
        if tools:
            body["tools"] = list(tools)
        if temperature is not None:
            body["temperature"] = temperature
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        last: Exception | None = None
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
                with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:500]
                last = LLMError(f"HTTP {exc.code}: {detail}")
                if exc.code < 500 and exc.code not in (408, 409, 425, 429):
                    raise last from exc
            except (
                urllib.error.URLError,
                TimeoutError,
                ConnectionError,
                json.JSONDecodeError,
            ) as exc:
                last = LLMError(f"transport: {exc!r}")
            else:
                choices = payload.get("choices") or []
                if not choices or not isinstance(choices[0].get("message"), dict):
                    last = LLMError(f"no choices in response: {str(payload)[:300]}")
                else:
                    u = payload.get("usage") or {}
                    usage = Usage(
                        int(u.get("prompt_tokens") or 0),
                        int(u.get("completion_tokens") or 0),
                        1,
                    )
                    self.total = self.total + usage
                    return ChatResult(
                        message=choices[0]["message"],
                        usage=usage,
                        finish_reason=choices[0].get("finish_reason"),
                        latency_s=time.monotonic() - started,
                        raw_model=payload.get("model"),
                    )
            if attempt < self.max_attempts:
                time.sleep(min(60.0, 2.0 * 2 ** (attempt - 1)) * (0.5 + random.random()))
        raise last or LLMError("chat failed")
