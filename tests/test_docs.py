"""Exercise examples directly from the source checkout, without paid services."""

import inspect
import re
from pathlib import Path
from typing import get_args

import recurva
from recurva.types import RunStatus

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs/source_en"


def run_blocks(page, *markers):
    path = DOCS / f"{page}.md"
    blocks = re.findall(r"^```python\n(.*?)^```", path.read_text(encoding="utf-8"), re.M | re.S)
    scope = {}
    for marker in markers:
        (block,) = [block for block in blocks if marker in block]
        exec(compile(block, str(path), "exec"), scope)
    return scope


def test_api_reference():
    page = (DOCS / "guides/api-reference.md").read_text(encoding="utf-8")
    names = set(re.findall(r"\b\w+\b", page))
    assert not set(recurva.__all__) - names
    status = page.split("## RunResult")[1].split("## Providers")[0]
    assert all(f"`{value}`" in status for value in get_args(RunStatus))
    for cls in (recurva.LayerDefinition, recurva.Controls, recurva.OpenAIProvider):
        section = page.split(f"## {cls.__name__}\n")[1].split("\n##")[0]
        fields = set(re.findall(r"^\| `(\w+)` \|", section, re.M))
        assert fields == {p for p in inspect.signature(cls).parameters if not p.startswith("_")}


def test_skill_discovery():
    for root in (ROOT / "skills", ROOT / ".claude/skills"):
        for path in root.glob("*/SKILL.md"):
            frontmatter = path.read_text(encoding="utf-8").split("---", 2)[1]
            assert f"name: {path.parent.name}" in frontmatter.splitlines()


def test_quickstart(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    run_blocks("get-started/quickstart", "class Climb")
    assert "completed 5 ['climb-1/s4/c0']" in capsys.readouterr().out


def test_nested_example(tmp_path):
    scope = run_blocks("guides/nested-layers", "NestingPolicy(", "class Episode")
    result = recurva.run(scope["outer"], tmp_path)
    assert result.status == "completed"
    assert result.cost["child_runs"] == 1
    assert 0 <= result.objective_x[result.candidates[0].id] <= 1


def test_shared_execution(tmp_path):
    scope = run_blocks("guides/evaluators", "class Rollout")
    result = recurva.run(scope["layer"], tmp_path)
    assert result.status == "completed"
    assert result.cost["evaluations"] == 2
    assert sum(e["type"] == "execution.finished" for e in recurva.Store(tmp_path).events()) == 1
    assert result.retained


def test_tree_boundary(tmp_path):
    scope = run_blocks("guides/defining-a-layer", "TreeValue(", "def no_deletions")
    store = recurva.Store(tmp_path)
    check = scope["no_deletions"](store)
    base = store.put_tree(scope["targets"]["harness"].files)
    assert check(base, base) is None
    assert check(base, store.put_tree({}))


def test_single_layer_and_baseline(tmp_path):
    scope = run_blocks("recipes/single-layer-search", "Accuracy(")
    result = recurva.run(scope["layer"], tmp_path)
    assert result.status == "completed"
    assert result.retained
    policy = run_blocks("guides/feedback-and-retention", "def strict_gain")["strict_gain"]
    base, other = result.candidates[:2]
    for score in (None, 0.25, 0.5, 0.75):
        expected = [other.id] if score == 0.75 else []
        assert policy([recurva.Scored(base, 0.5), recurva.Scored(other, score)], None) == expected


def test_provider_example(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for prefix in ("", "JUDGE_"):
        monkeypatch.setenv(prefix + "LLM_API_KEY", "offline")
        monkeypatch.setenv(prefix + "LLM_BASE_URL", f"https://{prefix.lower()}example.invalid")
    scope = run_blocks("guides/models", "prefix=")
    models = scope["exp"].models
    assert models["default"].base_url == "https://example.invalid"
    assert models["judge"].base_url == "https://judge_example.invalid"


def test_resume_example():
    run_blocks("guides/resume", "exp.interrupt()")
