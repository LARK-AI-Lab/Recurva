import json
import os
from pathlib import Path

import pytest

from examples.harvey.author_trajectory import AuthorTrajectory, events


def call(key, args):
    return {"id": key, "function": {"name": "read", "arguments": json.dumps(args)}}


def test_parallel_tool_results_matched_by_id():
    mapped = events(
        [
            {"attempt": 1},
            {
                "role": "assistant",
                "tool_calls": [call("a", {"path": "one"}), call("b", {"path": "two"})],
            },
            {"role": "tool", "tool_call_id": "b", "content": "two returned"},
            {"role": "tool", "tool_call_id": "a", "content": "one returned"},
            {"role": "assistant", "reasoning_content": "consider", "content": "conclude"},
        ]
    )
    assert [m["state"]["output"] for m in mapped[:2]] == ["one returned", "two returned"]
    assert [m["type"] for m in mapped[2:]] == ["reasoning", "text"]
    with pytest.raises(ValueError, match="no matching"):
        events(
            [
                {"role": "assistant", "tool_calls": [call("a", {})]},
                {"attempt": 2},
                {"role": "tool", "tool_call_id": "a", "content": "stale"},
            ]
        )


def test_original_renderer_observation_and_argument_limits(tmp_path):
    path = os.environ.get("RECURVA_HARVEY_AUTHOR_SPEC")
    if not path:
        pytest.skip("requires the pinned Harness² source and spec")
    config = json.loads(Path(path).read_text())
    renderer = AuthorTrajectory(config["author_root"], config["author_inventory"])
    raw = tmp_path / "trajectory.full.json"
    raw.write_text(
        json.dumps(
            [
                {"attempt": 1},
                {"role": "assistant", "tool_calls": [call("1", {"path": "a" * 600})]},
                {"role": "tool", "tool_call_id": "1", "content": "b" * 50005},
            ]
        )
    )
    output = renderer.render(raw)
    assert "[ACTION] read(" in output and "a" * 401 not in output
    assert "[OBSERVATION] " + "b" * 50000 + "…(+5 chars" in output
    assert "b" * 50005 not in output


def test_compact_history_keeps_calls_and_both_ends_without_mutating_raw():
    from examples.harvey.author_trajectory import HISTORY_BYTES, TOOL_BYTES, editor_messages

    content = "start " + "多🙂" * 8000 + " error on last line"
    messages = [{"role": "system", "content": "original author prompt"}]
    for i in range(80):
        messages.extend(
            [
                {"role": "assistant", "tool_calls": [call(str(i), {})]},
                {"role": "tool", "tool_call_id": str(i), "content": content},
            ]
        )
    projected = editor_messages(messages)
    total = 0
    for before, after in zip(messages, projected, strict=True):
        if before["role"] != "tool":
            assert before == after
            continue
        assert before["tool_call_id"] == after["tool_call_id"]
        assert before["content"] == content
        assert after["content"].startswith("start") and after["content"].endswith("last line")
        size = len(after["content"].encode())
        assert size <= TOOL_BYTES
        total += size
    assert total <= HISTORY_BYTES


def test_editor_wire_limit_refuses_before_network(monkeypatch):
    from examples.harvey.author_trajectory import EDITOR_REQUEST_BYTES
    from examples.harvey.key_provider import KeyQuotaProvider
    from recurva.models import OpenAIProvider

    monkeypatch.setattr(OpenAIProvider, "_post", lambda *a: pytest.fail("network reached"))
    provider = KeyQuotaProvider(
        byte_limit=EDITOR_REQUEST_BYTES,
        model="test",
        name="improver",
        api_key="fixture",
        base_url="https://local.invalid",
    )
    with pytest.raises(RuntimeError, match="byte limit"):
        provider._chat([{"role": "assistant", "content": "界" * (EDITOR_REQUEST_BYTES // 3)}], {})
