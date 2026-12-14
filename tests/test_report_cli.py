"""The report CLI is a public entry point; each output format must survive a real run."""

import json
import subprocess
import sys
from pathlib import Path

from recurva import (
    Candidate,
    Commit,
    Controls,
    EvaluationRecord,
    Experiment,
    LayerDefinition,
    MethodBase,
    primary_metric,
)

REPO_ROOT = str(Path(__file__).resolve().parents[1])


class Climb(MethodBase):
    async def step(self, ctx):
        views = ctx.feedback.views()
        x = views[-1].payload["calib"]["diagnostics"]["x"] + 1 if views else 0
        return Commit([Candidate({"x": ctx.put_json(x)}, name="up", main=True)])


class Score:
    async def evaluate(self, cand, ctx):
        x = ctx.read_json(cand.targets["x"])
        return EvaluationRecord(metrics={"score": -abs(x - 2)}, diagnostics={"x": x})


def _layer():
    return LayerDefinition(
        name="climb",
        targets={"x": 0},
        method=Climb,
        x={"calib": Score()},
        y={"heldout": Score()},
        objective_y=primary_metric("score"),
        controls=Controls(max_steps=3),
    )


def _report(root: Path, *args: str) -> str:
    out = subprocess.run(
        [sys.executable, "-m", "recurva.report", str(root), *args],
        capture_output=True,
        text=True,
        env={"PYTHONPATH": REPO_ROOT, "PATH": "/usr/bin:/bin"},
    )
    assert out.returncode == 0, out.stderr
    return out.stdout


async def test_report_cli_formats(tmp_path: Path):
    root = tmp_path / "exp"
    assert (await Experiment(root).run(_layer())).status == "completed"

    tree = _report(root)
    assert "climb-1" in tree and "usage by source" in tree

    # --json used to crash: RunInfo.active is a set, which json.dumps cannot encode.
    payload = json.loads(_report(root, "--json"))
    (run,) = payload.values()
    assert run["status"] == "completed"
    # points are metric series only: 3 steps x {x:calib:score, y:heldout:score}
    assert run["points"] == 6
    assert run["active"] == []  # the set is rendered as a sorted list

    csv_path, html_path = tmp_path / "m.csv", tmp_path / "r.html"
    _report(root, "--csv", str(csv_path), "--html", str(html_path))
    assert csv_path.read_text().splitlines()[0].startswith("run")
    assert "<svg" in html_path.read_text()

    priced = _report(root, "--price", "input_tokens=0.3,output_tokens=1.2")
    assert "climb-1" in priced
