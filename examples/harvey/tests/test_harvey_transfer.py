import json

import pytest

from examples.harvey.author_trajectory import COMPACT_FORMAT, HISTORY_BYTES, TOOL_BYTES
from examples.harvey.transfer_audit import _presented_tool_replies, read_results

NAME = "context/library/harnesses/a__b/EXPERIENCE.md"


def _call(path=NAME, **options):
    return {
        "role": "assistant",
        "tool_calls": [
            {
                "id": "id",
                "function": {
                    "name": "read",
                    "arguments": json.dumps({"file_path": "evidence/" + path, **options}),
                },
            }
        ],
    }


def _reply(contents, key="id"):
    return {"role": "tool", "tool_call_id": key, "content": contents}


def test_read_requires_previous_file_contents_and_matching_call():
    text = "first\nsecond\n"
    msgs = [
        _call(),
        _reply(text),
        _call(limit=1),
        _reply("first"),
        _call(),
        _reply("unrelated"),
        _call(),
        _reply(text, key="other"),
        _call("context/library/INDEX.md"),
        _reply(text),
        _call(),
        {"attempt": 2},
        _reply(text),
        _call(),
        _reply("Error: missing file"),
    ]
    assert read_results(msgs, NAME, text) == {"full_reads": 1, "partial_reads": 1}


@pytest.mark.parametrize("compact", [True, False])
def test_experience_presentation_uses_outbound_turns_and_resets_attempts(compact):
    text = "first\n" + "证据" * TOOL_BYTES + "\nlast\n"
    messages = [
        {"attempt": 1},
        _call(),
        _reply(text),
        _call(limit=1),
        _reply("first"),
        _call(),
        _reply(text),  # no later successful response in attempt 1
        {"attempt": 2},
        _call(),  # same tool ID starts a fresh turn and cannot carry attempt 1 text
        _reply(text),  # final raw tool return with no subsequent model result
    ]
    presented = _presented_tool_replies(messages, compact=compact)
    assert read_results(messages, NAME, text, presented=presented) == {
        "full_reads": 3,
        "partial_reads": 1,
        "full_reads_presented": 0 if compact else 1,
        "partial_reads_presented": 2 if compact else 1,
    }


def test_compact_total_history_can_clip_a_reply_below_the_individual_cap():
    text = "earlier experience " * 180
    call = _call()
    other_count = HISTORY_BYTES // TOOL_BYTES
    call["tool_calls"].extend(
        {
            "id": str(i),
            "function": {"name": "bash", "arguments": json.dumps({"command": "fixture"})},
        }
        for i in range(other_count)
    )
    messages = [
        call,
        _reply(text),
        *(_reply("x" * TOOL_BYTES, key=str(i)) for i in range(other_count)),
        {"role": "assistant", "content": "Done"},
    ]
    assert len(text.encode()) < TOOL_BYTES
    presented = _presented_tool_replies(messages, compact=True)
    assert read_results(messages, NAME, text, presented=presented) == {
        "full_reads": 1,
        "partial_reads": 0,
        "full_reads_presented": 0,
        "partial_reads_presented": 1,
    }


def test_two_task_audit_binds_prior_seal_mounted_file_and_tool_return(tmp_path):
    from types import SimpleNamespace

    from examples.harvey.lab_executor import _public
    from examples.harvey.online.planner import digest
    from examples.harvey.online.protocol import evidence_files, parse_experience
    from examples.harvey.transfer_audit import audit
    from recurva.store import Store

    store = Store(tmp_path / "recurva")
    (tmp_path / "declaration.json").write_text(
        json.dumps(
            {
                "execution": {
                    "trajectory_format": COMPACT_FORMAT,
                    "editor_context_limits_bytes": {"history": HISTORY_BYTES, "tool": TOOL_BYTES},
                },
            }
        )
    )
    first, second, third = "finance/a", "finance/b", "finance/c"
    reflection = "<experience>cue: dates\nlesson: Check dates\nevidence: memo</experience>"
    payload = {
        "task_id": first,
        "phase": "reflect",
        "harness": {"system_prompt.md": "test"},
        "experience": parse_experience(reflection),
        "reflection": reflection,
    }
    ref = digest(payload)
    pool = {ref: store.put_json(payload).to_json()}
    plan = SimpleNamespace(
        task_id=second,
        phase="propose_domain",
        mode="improve",
        evidence_refs=(),
        library_refs=(ref,),
    )
    files = evidence_files(plan, {ref: payload})
    path = "context/library/harnesses/finance__a/EXPERIENCE.md"
    attempt = tmp_path / "attempts/x"
    for name, text in files.items():
        out = attempt / "documents/evidence" / name
        out.parent.mkdir(exist_ok=True, parents=True)
        out.write_text(text)
    messages = [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "xyz",
                    "function": {
                        "name": "read",
                        "arguments": json.dumps(
                            {"file_path": "/workspace/documents/evidence/" + path}
                        ),
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": "xyz", "content": files[path]},
        {"role": "assistant", "content": "I compared the dates."},
    ]
    raw = json.dumps(messages)
    (attempt / "trajectory.full.json").write_text(raw)
    editor = {"task_id": second, "phase": plan.phase, "trajectory": _public(raw)}
    targets = [
        {"task_id": first, "head": {"snapshots": pool}},
        {
            "task_id": second,
            "head": {"snapshots": {**pool, digest(editor): store.put_json(editor).to_json()}},
        },
        {"task_id": third, "head": {"snapshots": pool}},
    ]
    (tmp_path / "sealed.json").write_text(
        json.dumps(
            {
                "tasks": targets,
                "experiences": [
                    {"cursor": 0, "task_id": first, "domain": "finance", "experience_ref": ref}
                ],
            }
        )
    )
    report = audit(tmp_path)
    assert report["eligible_task_pairs"] == 2  # third task has no retained editor
    assert report["pairs_with_full_read"] == report["pairs_with_full_read_presented"] == 1
    assert report["editors"][0]["source"] == first
    (attempt / "documents/evidence" / path).write_text("changed")
    with pytest.raises(ValueError, match="Mounted library file differs"):
        audit(tmp_path)
