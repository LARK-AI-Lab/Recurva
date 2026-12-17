import errno

import pytest

from examples.harvey.lab_executor import stage_result
from examples.harvey.online.planner import StagePlan

ENTRY = """<experience>
cue: Several sources give different dates
lesson: Keep a timeline with a source for each date
evidence: The timeline exposed a discrepancy
confidence: high
</experience>"""
OTHER_ENTRY = ENTRY.replace("Keep a timeline", "Compare the accounts")
NO_ENTRY = "<edits>Updated the checklist</edits>\nNO_ENTRY"


def reflect(folder, *, success=True):
    (folder / "trajectory.full.json").write_text("[]")
    plan = StagePlan("op", "cfg", 0, "area/first", "reflect", "improve", "h0", (), ())
    result = {
        "execution": {"status": "ok" if success else "failed", "error": "" if success else "stop"},
        "notes": "",
        "attempts": [],
    }
    envelope = stage_result(plan, {}, folder, result)["envelope"]
    outcome = envelope["outcome"]
    return outcome, envelope["artifacts"][outcome["outcome_ref"]]


@pytest.mark.parametrize(
    ("canonical", "nested", "expected", "delivered"),
    [
        (None, ENTRY, ENTRY, True),
        ("Wrote the file.", ENTRY, ENTRY, True),
        (ENTRY, OTHER_ENTRY, ENTRY, True),
        (NO_ENTRY, ENTRY, NO_ENTRY, False),
        (None, NO_ENTRY, NO_ENTRY, False),
        ("Partial note", None, "Partial note", False),
        (None, None, "", False),
    ],
)
def test_reflection_handoff(tmp_path, canonical, nested, expected, delivered):
    output = tmp_path / "output"
    (output / "output").mkdir(parents=True)
    if canonical is not None:
        (output / "reflection.md").write_text(canonical)
    if nested is not None:
        (output / "output" / "reflection.md").write_text(nested)

    outcome, payload = reflect(tmp_path)
    assert payload["reflection"] == expected
    assert outcome["delivered"] is delivered
    if delivered:
        assert payload["experience"]["lesson"] == "Keep a timeline with a source for each date"
    else:
        assert payload["experience"] == {}


def test_failed_reflection_does_not_add_experience(tmp_path):
    nested = tmp_path / "output/output"
    nested.mkdir(parents=True)
    (nested / "reflection.md").write_text(ENTRY)
    outcome, payload = reflect(tmp_path, success=False)
    assert outcome["status"] == "failed"
    assert not outcome["delivered"]
    assert payload["experience"] == {}


@pytest.mark.parametrize("link_name", ["output", "output/output", "output/output/reflection.md"])
def test_reflection_rejects_symlinks(tmp_path, link_name):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "reflection.md").write_text(ENTRY)
    link = tmp_path / link_name
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(outside / "reflection.md" if link.suffix else outside)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314 or exc.errno in (errno.EPERM, errno.ENOTSUP):
            pytest.skip(f"Cannot create symlinks on this system: {exc}")
        raise
    with pytest.raises(ValueError, match="reflection path"):
        reflect(tmp_path)


def test_nested_reflection_uses_original_grader_verdict_check(tmp_path):
    nested = tmp_path / "output/output"
    nested.mkdir(parents=True)
    (nested / "reflection.md").write_text(ENTRY.replace("high", "deterministic_eval_result"))
    with pytest.raises(ValueError, match="grader-verdict"):
        reflect(tmp_path)
