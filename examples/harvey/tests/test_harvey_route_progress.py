import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from examples.harvey import grade_pilot, run_test100
from examples.harvey.paths import task_data_root


def test_task_data_root_requires_unambiguous_location(tmp_path, monkeypatch):
    monkeypatch.delenv("RECURVA_HARVEY_DATA_ROOT", raising=False)
    runtime = tmp_path / ".runtime"
    default = runtime / "harvey-harness2-data"
    assert task_data_root(tmp_path) == default
    legacy = runtime / "harvey-harness2-data-1"
    legacy.mkdir(parents=True)
    assert task_data_root(tmp_path) == legacy
    (runtime / "harvey-harness2-data-2").mkdir()
    with pytest.raises(ValueError, match="RECURVA_HARVEY_DATA_ROOT"):
        task_data_root(tmp_path)
    default.mkdir()
    assert task_data_root(tmp_path) == default
    monkeypatch.setenv("RECURVA_HARVEY_DATA_ROOT", str(legacy))
    assert task_data_root(tmp_path) == legacy


def test_registry_requires_both_arms_and_a_completed_terminal(tmp_path):
    area = "finance"
    arm = tmp_path / area / "base"
    (arm / "recurva").mkdir(parents=True)
    (arm / "sealed.json").write_text(json.dumps({"tasks": [{"task_id": "a"}]}))
    events = arm / "recurva/events.jsonl"
    events.write_text('{"type":"experiment.finished","status":"failed","t":0,"seq":1}\n')
    assert len(run_test100._remaining_arms(tmp_path, [area])) == 2
    events.write_text('{"type":"experiment.finished","status":"completed","t":0,"seq":2}\n')
    assert run_test100._remaining_arms(tmp_path, [area]) == [(area, "h2-rear-k1")]
    with events.open("a") as f:
        f.write('{"type":"experiment.resumed","already_finished":true}\n')
    assert run_test100._is_sealed(arm)
    with events.open("a") as f:
        f.write('{"type":"experiment.resumed","t":0,"seq":4}\n')
    assert not run_test100._is_sealed(arm)


@pytest.mark.parametrize(
    "areas", [[], ["--areas"], ["--areas", "a", "b"], ["--areas", "a", "--graded-subdir", "graded"]]
)
def test_selected_grading_cannot_launch_or_overwrite_full_run(tmp_path, monkeypatch, areas):
    (tmp_path / "manifest.json").write_text(json.dumps({"areas": {"a": 1, "b": 1}}))
    monkeypatch.setattr(
        "sys.argv",
        [
            "run",
            "--project",
            ".",
            "--specs",
            str(tmp_path),
            "--out",
            str(tmp_path),
            "--primary-env",
            "a",
            "--second-env",
            "b",
            "--grade-selected",
            *areas,
        ],
    )
    monkeypatch.setattr(run_test100, "dotenv_values", lambda _: pytest.fail("read credentials"))
    with pytest.raises(SystemExit) as exc:
        run_test100.main()
    assert exc.value.code == 2


def test_partial_retry_cannot_grade_a_single_domain(tmp_path, monkeypatch):
    (tmp_path / "manifest.json").write_text(
        json.dumps({"split": "test", "areas": {"a": 1, "b": 1}})
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "grade",
            "--specs",
            str(tmp_path),
            "--project",
            ".",
            "--cohort",
            "a=a",
            "--output",
            str(tmp_path / "graded"),
        ],
    )
    with pytest.raises(ValueError, match="All declared test domains"):
        grade_pilot.main()
    assert not Path(tmp_path / "graded").exists()


@pytest.mark.parametrize("subdir", [None, "custom-grades"])
def test_selected_coordinator_forwards_flag_with_existing_seals(tmp_path, monkeypatch, subdir):
    monkeypatch.setattr(run_test100, "validate_run_specs", lambda *args: None)
    specs, out = tmp_path / "specs", tmp_path / "run"
    specs.mkdir()
    (specs / "manifest.json").write_text(json.dumps({"areas": {"a": 1, "b": 1}}))
    for arm in ("base", "h2-rear-k1"):
        root = out / "a" / arm
        (root / "recurva").mkdir(parents=True)
        (root / "sealed.json").write_text("{}")
        (root / "recurva/events.jsonl").write_text(
            '{"type":"experiment.finished","status":"completed"}\n'
        )

    monkeypatch.setattr(
        run_test100,
        "dotenv_values",
        lambda _: {
            "OPENAI_API_KEY": "primary",
            "SECOND_API_KEY": "secondary",
            "OPENAI_BASE_URL": "http://127.0.0.1",
        },
    )
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(run_test100.subprocess, "run", run)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run",
            "--project",
            str(tmp_path),
            "--specs",
            str(specs),
            "--out",
            str(out),
            "--primary-env",
            "primary",
            "--second-env",
            "secondary",
            "--areas",
            "a",
            "--grade-selected",
            *(["--graded-subdir", subdir] if subdir else []),
        ],
    )
    with pytest.raises(SystemExit) as exc:
        run_test100.main()
    assert exc.value.code == 0
    assert len(calls) == 1
    assert calls[0][1:3] == ["-m", "examples.harvey.grade_pilot"]
    assert "--grade-selected" in calls[0]
    assert calls[0][-2:] == ["--cohort", f"a={out / 'a'}"]
    assert calls[0][calls[0].index("--output") + 1] == str(out / (subdir or "graded-selected"))


def test_legacy_store_still_resumes_without_creating_another_store(tmp_path):
    from examples.harvey.paths import store_path

    assert store_path(tmp_path) == tmp_path / "recurva"
    old = tmp_path / "gear"
    old.mkdir()
    (tmp_path / "sealed.json").write_text("{}")
    (old / "events.jsonl").write_text('{"type":"experiment.finished","status":"completed"}\n')
    assert store_path(tmp_path) == old
    assert run_test100._is_sealed(tmp_path)
    assert not (tmp_path / "recurva").exists()
