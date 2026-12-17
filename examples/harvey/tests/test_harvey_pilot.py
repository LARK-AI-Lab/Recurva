import json
from io import BytesIO
from types import SimpleNamespace
from urllib.request import Request

import pytest

from examples.harvey.pilot_provider import PilotProvider
from examples.harvey.run_pilot import _open_ledger
from recurva.models import OpenAIProvider, read_sse_stream


def test_dev_budget_keeps_cap_and_requires_an_existing_ledger():
    accounting = SimpleNamespace(
        BudgetLedger=lambda path, amount, require_existing: (path, amount, require_existing)
    )
    cfg = {"budget_ledger": "ledger", "budget_micro_yuan": 1000}
    assert _open_ledger(accounting, cfg) == ("ledger", 1000, True)
    for invalid in (0, True, 500_000_001):
        with pytest.raises(ValueError, match="budget_micro_yuan"):
            _open_ledger(accounting, {**cfg, "budget_micro_yuan": invalid})


def test_stream_billing_uses_terminal_summary():
    def stream(summaries):
        frames = [
            {
                "choices": [{"finish_reason": "stop", "delta": {"content": "ok"}}],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0},
            }
        ]
        frames += [{"choices": [], "usage": u} for u in summaries]
        return BytesIO(b"".join(b"data: " + json.dumps(f).encode() + b"\n" for f in frames))

    final = {"prompt_tokens": 7, "completion_tokens": 2}
    assert read_sse_stream(stream([]))["usage"] == {}
    assert read_sse_stream(stream([final]))["usage"] == final
    with pytest.raises(ValueError, match="conflicting"):
        read_sse_stream(stream([final, {"prompt_tokens": 9, "completion_tokens": 4}]))


def test_paid_attempts_reserve_against_same_account_and_retry(tmp_path, monkeypatch):
    import os
    from pathlib import Path

    from examples.harvey.run_pilot import accounting_module

    p = os.environ.get("RECURVA_HARVEY_TASK_PACKAGE")
    if not p:
        pytest.skip("requires the existing Harvey accounting package")
    accounting = accounting_module(Path(p))
    ledger = accounting.BudgetLedger(tmp_path / "ledger.sqlite", 1_000_000)
    provider = PilotProvider(
        ledger=ledger,
        accounting=accounting,
        byte_limit=10000,
        model="DeepSeek-V4.1-Flash-1017",
        name="solver",
        base_url="https://local.invalid",
        api_key="fixture",
        max_attempts=2,
        max_backoff_s=0,
    )
    calls = []

    def post(self, request, timeout):
        calls.append(True)
        if len(calls) == 1:
            raise TimeoutError()
        return {
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 123, "completion_tokens": 10},
        }

    monkeypatch.setattr(OpenAIProvider, "_post", post)
    response = provider._chat([], {"max_tokens": 10})
    assert response.attempts == 2
    with ledger.connect() as db:
        states = list(db.execute("SELECT state,usage,actual FROM calls ORDER BY rowid"))
    assert states[0][0:2] == ("accounted_unknown", None)
    assert states[1][0] == "complete"
    # Simulate another already-open attempt holding most of the same account.
    ledger.reserve("other", 600000)
    with pytest.raises(accounting.BudgetError, match="exhausted"):
        provider._post(Request("https://local.invalid", data=b'{"max_tokens":10}'), 1)
    assert len(calls) == 2
