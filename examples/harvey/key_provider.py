"""Use the gateway's actual allowance and retain Recurva's ordinary usage evidence."""

import http.client
import json
import threading
import time
import urllib.error
import urllib.request
from io import BytesIO

from recurva.models import OpenAIProvider, read_sse_stream, set_read_timeout


class KeyQuotaProvider(OpenAIProvider):
    def __init__(
        self,
        *,
        byte_limit,
        api_keys=(),
        start_index=0,
        cooldown_s=15.0,
        concurrent_cooldown_s=3.0,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.byte_limit = byte_limit
        self.cooldown_s = float(cooldown_s)
        self.concurrent_cooldown_s = float(concurrent_cooldown_s)
        keys = tuple(dict.fromkeys(k.strip() for k in api_keys if k and k.strip()))
        self._api_keys = keys or (self.api_key,)
        self._key_lock = threading.Lock()
        self._next_key = start_index % len(self._api_keys)
        self._cooldown_until = {k: 0.0 for k in self._api_keys}

    def _pick_key(self):
        wait_s = 0.0
        with self._key_lock:
            now = time.monotonic()
            n = len(self._api_keys)
            for offset in range(n):
                idx = (self._next_key + offset) % n
                cand = self._api_keys[idx]
                if self._cooldown_until[cand] <= now:
                    self._next_key = (idx + 1) % n
                    return cand
            # All keys are currently cooling down after 429: pick earliest recovery.
            best_idx = min(range(n), key=lambda i: self._cooldown_until[self._api_keys[i]])
            key = self._api_keys[best_idx]
            wait_s = max(0.0, self._cooldown_until[key] - now)
            self._next_key = (best_idx + 1) % n
        if wait_s > 0:
            time.sleep(wait_s)
        return key

    def _mark_rate_limited(self, key, duration_s=None):
        delay = self.cooldown_s if duration_s is None else float(duration_s)
        if delay <= 0:
            return
        with self._key_lock:
            self._cooldown_until[key] = max(self._cooldown_until[key], time.monotonic() + delay)

    def _post(self, request, timeout):
        if len(request.data) > self.byte_limit:
            raise RuntimeError("Harvey request byte limit exceeded")
        key = self._pick_key()
        request.add_header("Authorization", f"Bearer {key}")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as resp:
                if "text/event-stream" in (resp.headers.get("Content-Type") or ""):
                    captured = []

                    class _TeeStream:
                        def __init__(self, inner):
                            self._inner = inner
                            self.fp = getattr(inner, "fp", None)

                        def __iter__(self):
                            for raw in self._inner:
                                if len(captured) < 8:
                                    captured.append(raw.decode("utf-8", "replace").strip()[:200])
                                yield raw

                    try:
                        payload = read_sse_stream(
                            _TeeStream(resp), idle_timeout_s=self.idle_timeout_s
                        )
                    except ValueError as err:
                        if "stream ended without a completion" in str(err):
                            self._mark_rate_limited(key, self.concurrent_cooldown_s)
                            sample = " | ".join(line for line in captured if line)[:240]
                            if sample:
                                raise ValueError(f"{err}; sse_head={sample}") from err
                        raise
                else:
                    payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                body = exc.read()
                text = body.decode("utf-8", "replace")
                is_concurrent = "GLOBAL_CONCURRENT_LIMIT" in text
                self._mark_rate_limited(
                    key, self.concurrent_cooldown_s if is_concurrent else self.cooldown_s
                )
                raise urllib.error.HTTPError(
                    exc.url, exc.code, exc.msg, exc.headers, BytesIO(body)
                ) from exc
            raise
        usage = payload.get("usage") or {}
        for field in ("prompt_tokens", "completion_tokens"):
            if type(usage.get(field)) is not int or usage[field] < 0:
                raise ValueError("Missing or invalid terminal provider usage")
        if usage["prompt_tokens"] == 0:
            raise ValueError("Missing prompt usage")
        return payload


_ADMISSION_CODES = {
    "TPM_LIMIT_EXCEEDED",
    "GLOBAL_CONCURRENT_LIMIT",
    "GLOBAL_CONCURRENT_LIMIT_EXCEEDED",
}
_MAX_REJECTION_BYTES = 65536


class _AdmissionRefused(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _admission_code(payload):
    if not isinstance(payload, dict):
        return None
    nested = payload.get("error")
    records = (payload, nested) if isinstance(nested, dict) else (payload,)
    codes = set()
    for record in records:
        if record.get("choices") not in (None, []) or any(
            record.get(key) is not None for key in ("usage", "delta", "finish_reason")
        ):
            return None
        param = record.get("param")
        if isinstance(param, str):
            try:
                param = json.loads(param)
            except (ValueError, RecursionError):
                return None
        for value in (
            record.get("code"),
            record.get("errorCode"),
            param.get("errorCode") if isinstance(param, dict) else None,
        ):
            if value in (None, 429, "429"):
                continue
            if not isinstance(value, str) or value not in _ADMISSION_CODES:
                return None
            codes.add(value)
    return next(iter(codes)) if len(codes) == 1 else None


def _checked_recovery_stream(response, idle_timeout, unknown):
    began = done = False
    refusal = None
    for raw in response:
        if not raw.endswith(b"\n"):
            raise unknown("truncated_sse_line")
        line = raw.strip()
        if not line.startswith(b"data:"):
            continue
        if done:
            raise unknown("data_after_stream_end")
        if not began:
            set_read_timeout(response, idle_timeout)
        chunk = line[5:].strip()
        if chunk == b"[DONE]":
            done = True
            continue
        frame = json.loads(chunk)
        if not isinstance(frame, dict) or refusal is not None:
            raise unknown("invalid_stream_frame")
        code = _admission_code(frame) if len(chunk) <= _MAX_REJECTION_BYTES else None
        if code is not None:
            if began:
                raise unknown("refusal_after_stream_data")
            refusal = code
        elif frame.get("error") is not None or frame.get("object") == "error":
            raise unknown("unclassified_stream_error")
        else:
            yield raw
        began = True
    if getattr(response, "length", None) not in (None, 0):
        raise unknown("incomplete_http_body")
    if refusal is not None:
        raise _AdmissionRefused(refusal)


class RecoveryQuotaProvider(KeyQuotaProvider):
    """Keep ordinary Recurva completions and retry only verified gateway refusals."""

    def _post(self, request, timeout):
        # The strict transport defines the shared exception and extends KeyQuotaProvider.
        from .strict_stream_provider import UnknownProviderUsage

        if len(request.data) > self.byte_limit:
            raise RuntimeError("Harvey request byte limit exceeded")
        key = self._pick_key()
        request.add_header("Authorization", f"Bearer {key}")
        try:
            with urllib.request.build_opener(_NoRedirect()).open(
                request, timeout=timeout
            ) as response:
                if "text/event-stream" in (response.headers.get("Content-Type") or ""):
                    payload = read_sse_stream(
                        _checked_recovery_stream(
                            response, self.idle_timeout_s, UnknownProviderUsage
                        )
                    )
                else:
                    payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            code = self._read_rejection(error, UnknownProviderUsage)
        except _AdmissionRefused as error:
            code = error.args[0]
        except (OSError, http.client.HTTPException):
            raise UnknownProviderUsage("transport_error") from None
        except (ValueError, TypeError, AttributeError, OverflowError, RecursionError):
            raise UnknownProviderUsage("invalid_completion") from None
        else:
            self._check_completion(payload, UnknownProviderUsage)
            return payload

        duration = self.concurrent_cooldown_s if code.startswith("GLOBAL_") else self.cooldown_s
        self._mark_rate_limited(key, duration)
        # The inherited retry loop sees only a trusted code, never the gateway body.
        raise urllib.error.HTTPError("", 429, code, {}, BytesIO(code.encode())) from None

    @staticmethod
    def _read_rejection(error, unknown):
        try:
            with error:
                if error.code != 429:
                    raise unknown(f"http_{error.code}") from None
                body = error.read(_MAX_REJECTION_BYTES + 1)
                complete = getattr(error.fp, "length", None) in (None, 0)
            code = (
                _admission_code(json.loads(body))
                if complete and len(body) <= _MAX_REJECTION_BYTES
                else None
            )
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            raise unknown("invalid_http_rejection") from None
        if code is None:
            raise unknown(f"http_{error.code}") from None
        return code

    @staticmethod
    def _check_completion(payload, unknown):
        if not isinstance(payload, dict) or payload.get("error") is not None:
            raise unknown("invalid_completion")
        choices = payload.get("choices")
        if (
            not isinstance(choices, list)
            or not choices
            or not isinstance(choices[0], dict)
            or not isinstance(choices[0].get("message"), dict)
        ):
            raise unknown("missing_completion")
        usage = payload.get("usage")
        if not isinstance(usage, dict):
            raise unknown("invalid_terminal_usage")
        prompt = usage.get("prompt_tokens")
        completion = usage.get("completion_tokens")
        if (
            type(prompt) is not int
            or type(completion) is not int
            or not 0 < prompt < 2**53
            or not 0 <= completion < 2**53
        ):
            raise unknown("invalid_terminal_usage")
        if "total_tokens" in usage and (
            type(usage["total_tokens"]) is not int or usage["total_tokens"] != prompt + completion
        ):
            raise unknown("invalid_terminal_usage")
