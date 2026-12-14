import json
from types import SimpleNamespace

import pytest

from examples.harvey.lab_executor import _public
from examples.harvey.online.planner import digest
from examples.harvey.online.protocol import evidence_files, parse_experience
from examples.harvey.test100_telemetry import render_telemetry, telemetry
from recurva.store import Store


def _json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def _mechanisms(root, store):
    h0 = {"system_prompt.md": "Check the source"}
    h1 = {"system_prompt.md": "Check dates against the source"}
    h0_ref = digest(h0)
    first, second = "finance/a", "finance/b"
    reflection = "<experience>cue: dates\nlesson: Check dates\nevidence: memo</experience>"
    experience = {
        "task_id": first,
        "phase": "reflect",
        "harness": h0,
        "reflection": reflection,
        "experience": parse_experience(reflection),
    }
    experience_ref = digest(experience)
    snapshots = {
        h0_ref: store.put_json(h0).to_json(),
        experience_ref: store.put_json(experience).to_json(),
    }
    phase = "propose_domain"
    plan = SimpleNamespace(
        task_id=second,
        phase=phase,
        mode="improve",
        evidence_refs=(),
        library_refs=(experience_ref,),
    )
    attempt = root / "attempts" / "x"
    files = evidence_files(plan, {experience_ref: experience})
    for name, contents in files.items():
        path = attempt / "documents/evidence" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
    name = "context/library/harnesses/finance__a/EXPERIENCE.md"
    messages = [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "read-1",
                    "function": {
                        "name": "read",
                        "arguments": json.dumps({"file_path": "evidence/" + name}),
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": "read-1", "content": files[name]},
    ]
    _json(attempt / "trajectory.full.json", messages)
    edit = {
        "task_id": second,
        "phase": phase,
        "trajectory": _public(json.dumps(messages)),
        "harness": h1,
        "attempts": {"fixture": {"status": "ok"}},
    }
    _json(root / "declaration.json", {"config": {"h0_ref": h0_ref}})
    _json(
        root / "sealed.json",
        {
            "tasks": [
                {"task_id": first, "head": {"snapshots": snapshots}},
                {
                    "task_id": second,
                    "head": {
                        "snapshots": {
                            **snapshots,
                            digest(edit): store.put_json(edit).to_json(),
                        }
                    },
                },
            ],
            "experiences": [
                {
                    "cursor": 0,
                    "task_id": first,
                    "domain": "finance",
                    "experience_ref": experience_ref,
                }
            ],
        },
    )


def _arm(root, arm, start):
    store = Store(root / "recurva")
    _json(root / "sealed.json", {})
    store.emit("experiment.started", t=start)
    store.emit("usage", source="step", amounts={"steps": 1}, sealed=False)
    store.emit(
        "usage",
        source="model:solver",
        model="DeepSeek",
        sealed=False,
        amounts={"input_tokens": 12.0, "output_tokens": 3.0, "model_calls": 1.0},
        attempts=4,
        errors=[
            "1s HTTP 429: TPM_LIMIT_EXCEEDED",
            "1s HTTP 429: GLOBAL_CONCURRENT_LIMIT",
            "2s transport error: TimeoutError('timed out')",
        ],
        failed_s=4.5,
        retry_wait_s=1.25,
    )
    store.emit("run.finished", cost={"input_tokens": 12.0, "output_tokens": 3.0})
    if arm == "h2-rear-k1":
        store.emit(
            "experiment.finished",
            t=start + 3,
            status="cancelled",
            overhead={"wall_s": 2.0, "store_s": 0.15, "ledger_s": 0.03},
        )
        store.emit("experiment.resumed", t=start + 7)
        store.emit(
            "usage",
            source="judge",
            amounts={"input_tokens": 8.0, "model_calls": 1.0},
            sealed=True,
            attempts=2,
            errors=["1s transport error: ValueError('Missing prompt usage')"],
        )
        _mechanisms(root, store)
    store.emit(
        "experiment.finished",
        t=start + 8,
        status="completed",
        overhead={"wall_s": 1.0, "store_s": 0.05, "ledger_s": 0.02},
    )


def test_telemetry_counts_charges_and_audits_without_adding_run_totals(tmp_path):
    _arm(tmp_path / "finance/base", "base", 10)
    _arm(tmp_path / "finance/h2-rear-k1", "h2-rear-k1", 15)
    Store(tmp_path / "finance/base/recurva").emit("experiment.resumed", already_finished=True)
    data = telemetry(tmp_path, ["finance"])
    assert data["detached_judge"] is None
    assert data["online_elapsed_wall_s"] == 13.0
    h2 = data["arms"]["h2-rear-k1"]
    assert h2["sum_area_elapsed_wall_s"] == 8.0
    assert h2["runtime_overhead"] == {
        "wall_s": 3.0,
        "store_s": 0.2,
        "ledger_s": 0.05,
        "sessions": 2,
        "fraction": 0.083333,
    }
    assert h2["usage"]["visible"] == {
        "input_tokens": 12,
        "output_tokens": 3,
        "model_calls": 1,
        "retries": 3,
        "retried_calls": 1,
        "failed_attempt_s": 4.5,
        "backoff_s": 1.25,
        "retry_categories": {"http_429_tpm": 1, "http_429_concurrency": 1, "timeout": 1},
    }
    assert h2["usage"]["sealed"]["input_tokens"] == 8
    assert h2["usage"]["sealed"]["retry_categories"] == {"missing_or_invalid_usage": 1}
    breakdown = data["areas"]["finance"]["arms"]["h2-rear-k1"]["by_model"]
    assert [(item["source"], item["model"]) for item in breakdown] == [
        ("model:solver", "DeepSeek"),
        ("judge", None),
    ]
    assert data["mechanisms"]["eligible_task_pairs"] == 1
    assert data["mechanisms"]["pairs_with_full_read"] == 1
    assert data["mechanisms"]["pairs_with_full_read_presented"] == 0
    assert data["mechanisms"]["proposals_with_changes"] == 1

    grade = tmp_path / "graded"
    _json(
        grade / "inputs.json",
        [
            {"cohort": "finance", "arm": "base", "answer": "answer-0"},
            {"cohort": "finance", "arm": "h2-rear-k1", "answer": None},
            {"cohort": "finance", "arm": "h2-rear-k1", "answer": "answer-2"},
        ],
    )
    _json(
        grade / "answer-00/judge-usage.jsonl",
        {
            "usage": {"input_tokens": 15, "output_tokens": 4, "model_calls": 1},
            "attempts": 3,
            "failed_s": 0.75,
            "retry_wait_s": 2.5,
        },
    )
    data = telemetry(tmp_path, ["finance", "finance"])
    judge = data["detached_judge"]
    assert judge["base"]["answers_with_receipts"] == 1
    assert judge["base"]["usage"]["retry_categories"] == {"unavailable": 2}
    assert judge["h2-rear-k1"]["answers_to_grade"] == 1
    assert judge["h2-rear-k1"]["answers_with_receipts"] == 0
    assert judge["h2-rear-k1"]["usage"] is None
    assert data["arms"]["base"]["usage"]["visible"]["input_tokens"] == 12
    markdown = "\n".join(render_telemetry(data))
    assert "Detached judge (1/1 answers)" in markdown
    assert "for 1 of 1 eligible prior-task pairs" in markdown
    assert "Bash and other tool paths are outside the measurement" in markdown


def test_telemetry_rejects_missing_seal_without_creating_store(tmp_path):
    with pytest.raises(ValueError, match="no seal"):
        telemetry(tmp_path, ["finance"])
    assert list(tmp_path.iterdir()) == []
