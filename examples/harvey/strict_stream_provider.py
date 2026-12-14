"""Opt-in Harvey transport that retries only explicit gateway admission refusals."""

import http.client
import json
import urllib.error
import urllib.request
from io import BytesIO

from recurva.models import ModelError, read_sse_stream, set_read_timeout

from .key_provider import KeyQuotaProvider

TRANSPORT = "harvey-strict-stream/v1"
_FINISH_REASONS = {"stop", "length", "tool_calls", "content_filter"}
_ADMISSION_CODES = {"GLOBAL_CONCURRENT_LIMIT_EXCEEDED", "TPM_LIMIT_EXCEEDED"}


class UnknownProviderUsage(ModelError):
    """The gateway may have charged for an attempt without a valid completion."""

    def __init__(self, reason):
        self.reason = reason
        super().__init__(f"Provider usage unknown ({reason})")


def _valid_usage(usage):
    if not isinstance(usage, dict):
        return False
    prompt, completion, total = (
        usage.get(key) for key in ("prompt_tokens", "completion_tokens", "total_tokens")
    )
    return (
        all(type(n) is int and 0 <= n < 2**53 for n in (prompt, completion, total))
        and prompt > 0
        and prompt + completion == total
    )


def _data_events(response, idle_timeout):
    """Read complete SSE events, including comments and multiline data."""
    data = []
    flowing = False
    for raw in response:
        if not raw.endswith(b"\n"):
            raise UnknownProviderUsage("truncated_sse_line")
        line = raw.rstrip(b"\r\n")
        if not line and data:
            yield b"\n".join(data)
            data.clear()
        elif line.startswith(b"data:"):
            if not flowing:
                set_read_timeout(response, idle_timeout)
                flowing = True
            data.append(line[5:].removeprefix(b" "))
    if response.length not in (None, 0):
        raise UnknownProviderUsage("incomplete_http_body")
    if data == [b"[DONE]"]:
        yield data[0]  # Some compatible servers omit the final blank line.
    elif data:
        raise UnknownProviderUsage("truncated_sse_event")


def _validate_choice(choice):
    if not isinstance(choice, dict) or type(choice.get("index")) is not int or choice["index"] != 0:
        raise UnknownProviderUsage("invalid_stream_choice")
    delta = choice.get("delta")
    finish = choice.get("finish_reason")
    if not isinstance(delta, dict) or (finish is not None and finish not in _FINISH_REASONS):
        raise UnknownProviderUsage("invalid_stream_choice")
    if delta.get("role") not in (None, "assistant") or delta.get("function_call") is not None:
        raise UnknownProviderUsage("invalid_stream_delta")
    for field in ("content", "reasoning_content"):
        if delta.get(field) is not None and not isinstance(delta[field], str):
            raise UnknownProviderUsage("invalid_stream_delta")
    return finish


def _validated_frames(response, idle_timeout):
    """Validate billing and stream order before feeding the Recurva accumulator."""
    identity = finish = usage = None
    done = False
    for data in _data_events(response, idle_timeout):
        if done:
            raise UnknownProviderUsage("data_after_stream_end")
        if data == b"[DONE]":
            done = True
            continue
        event = json.loads(data.decode("utf-8"))
        if not isinstance(event, dict):
            raise UnknownProviderUsage("invalid_stream_event")
        current = event.get("id"), event.get("model")
        choices = event.get("choices")
        if (
            not all(isinstance(part, str) and part for part in current)
            or event.get("object") != "chat.completion.chunk"
            or type(event.get("created")) is not int
            or (identity is not None and current != identity)
            or not isinstance(choices, list)
            or event.get("error") is not None
        ):
            raise UnknownProviderUsage("invalid_stream_envelope")
        identity = current
        if choices:
            if len(choices) != 1 or finish is not None:
                raise UnknownProviderUsage("unexpected_stream_choice")
            finish = _validate_choice(choices[0])
            # The gateway can attach zero placeholders to choice frames.
            # Only a separate summary after the final choice is authoritative.
        elif event.get("usage") is not None:
            summary = event["usage"]
            if finish is None or not _valid_usage(summary):
                raise UnknownProviderUsage("invalid_terminal_usage")
            if usage is not None and usage != summary:
                raise UnknownProviderUsage("conflicting_terminal_usage")
            usage = summary
        yield b"data: " + data.replace(b"\n", b"") + b"\n"
    if finish is None or usage is None:
        raise UnknownProviderUsage("missing_terminal_usage_or_finish")


def _admission_rejection(body):
    """Recognize only the gateway's bounded, explicitly coded 429 refusals."""
    try:
        value = json.loads(body)
        if (
            not isinstance(value, dict)
            or value.get("usage") is not None
            or value.get("choices") not in (None, [])
        ):
            return None
        detail = value.get("error")
        param = value.get("param") or (detail.get("param") if isinstance(detail, dict) else None)
        if isinstance(param, str):
            param = json.loads(param)
        code = param.get("errorCode") if isinstance(param, dict) else None
        return code if isinstance(code, str) and code in _ADMISSION_CODES else None
    except (ValueError, RecursionError):
        return None


class StrictStreamProvider(KeyQuotaProvider):
    def _post(self, request, timeout):
        if len(request.data) > self.byte_limit:
            raise ModelError("Harvey request byte limit exceeded")
        count = json.loads(request.data).get("n", 1)
        if type(count) is not int or count != 1 or not self.stream:
            raise ModelError("Harvey strict stream transport requires one streamed choice")
        request.add_header("Authorization", f"Bearer {self._pick_key()}")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                if response.headers.get_content_type() != "text/event-stream":
                    raise UnknownProviderUsage("unexpected_response_type")
                payload = read_sse_stream(_validated_frames(response, self.idle_timeout_s))
                result = payload["choices"][0]
                calls = result["message"].get("tool_calls", [])
                ids = [call["id"] for call in calls]
                if (
                    any(not isinstance(value, str) or not value for value in ids)
                    or len(set(ids)) != len(ids)
                    or any(not call["function"]["name"] for call in calls)
                    or (result["finish_reason"] == "tool_calls" and not calls)
                ):
                    raise UnknownProviderUsage("incomplete_stream_tools")
                return payload
        except urllib.error.HTTPError as error:
            self._raise_http_error(error)
        except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError) as error:
            # The inherited retry loop catches these exception types. At the
            # HTTP boundary they may follow admission or billable generation.
            reason = "stream_transport_error" if isinstance(error, OSError) else "invalid_stream"
            raise UnknownProviderUsage(reason) from None

    @staticmethod
    def _raise_http_error(error):
        try:
            with error:
                body = error.read(65537) if error.code == 429 else b""
        except (OSError, http.client.HTTPException):
            raise UnknownProviderUsage("incomplete_http_rejection") from None
        code = _admission_rejection(body) if len(body) <= 65536 else None
        if code:
            # The shared 429 retry still rotates keys and accounts retry time.
            # Its diagnostics receive only a fixed code, never the raw body.
            raise urllib.error.HTTPError("", 429, code, {}, BytesIO(code.encode())) from None
        raise UnknownProviderUsage(f"http_{error.code}") from None
