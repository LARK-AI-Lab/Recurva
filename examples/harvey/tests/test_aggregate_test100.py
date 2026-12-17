import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

from examples.harvey import aggregate_test100 as report
from examples.harvey import grade_pilot, prepare_test100, run_test100
from examples.harvey.author_trajectory import COMPACT_FORMAT
from examples.harvey.online.planner import digest
from recurva.store import Store

SVG_NS = {"svg": "http://www.w3.org/2000/svg"}
OLD_VERSION = {
    "source": digest("old-source"),
    "operator_sources": {"run_with_key.py": "a" * 64, "key_provider.py": "b" * 64},
}
NEW_VERSION = {
    "source": digest("new-source"),
    "operator_sources": {"run_with_key.py": "c" * 64, "key_provider.py": "d" * 64},
}
MODEL_RESOURCES = {"solver": "solver", "improver": "improver"}


def _write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


@pytest.fixture
def comparison(tmp_path, monkeypatch):
    root = tmp_path / "run"
    specs = root / "specs"
    grades = root / "graded"
    specs.mkdir(parents=True)
    grades.mkdir()
    # Exercise the full registered-plan checks without distributing Harvey tasks.
    areas = {
        f"area-{i:02}": [f"area-{i:02}/task-{j}" for j in range(5 if i < 4 else 4)]
        for i in range(24)
    }
    ids = [task for tasks in areas.values() for task in tasks]
    order = {"seed": 42, "within_domain_order": areas, "order": ids, "order_sha256": digest(ids)}
    locks = tmp_path / "downstreams/tasks/docs/harvey-harness2"
    locks.mkdir(parents=True)
    split = locks / "split.lock.json"
    orders = locks / "stream-orders.json"
    _write_json(split, {"test": ids, "dev": [f"dev/{i}" for i in range(24)]})
    _write_json(orders, {"orders": [order]})
    monkeypatch.setattr(report, "SPLIT_SHA256", hashlib.sha256(split.read_bytes()).hexdigest())
    monkeypatch.setattr(report, "ORDERS_SHA256", hashlib.sha256(orders.read_bytes()).hexdigest())
    _write_json(
        specs / "manifest.json",
        {
            "seed": order["seed"],
            "split": "test",
            "total_tasks": 100,
            "areas": {area: len(tasks) for area, tasks in areas.items()},
        },
    )
    entries, results = [], []
    failed_task = order["order"][0]
    for area, tasks in sorted(areas.items()):
        (specs / area).mkdir()
        for arm in report.ARMS:
            run = root / area / arm
            store = Store(run / "recurva")
            store.emit("experiment.started", models=MODEL_RESOURCES)
            stream = {"arm": arm, "task_ids": tasks, "order_digest": digest(tasks)}
            spec = {
                "split": "test",
                "stream": stream,
                "h0": {"system_prompt.md": "fixture"},
                "backend": {
                    "python": sys.executable,
                    "image": "fixture-image",
                    "solver_model": "DeepSeek-V4.1-Flash-1017",
                    "improver_model": "GLM-5.3",
                    "judge_model": "Kimi-K3",
                    "limits": {"max_output_tokens": 65536, "max_request_bytes": 4000000},
                },
            }
            _write_json(specs / area / f"{area}-{arm}.spec.json", spec)
            _write_json(
                run / "declaration.json",
                {
                    "config": stream,
                    "execution": {
                        **OLD_VERSION,
                        "endpoint": digest("fixture-endpoint"),
                        "spec_digest": digest(spec),
                        "trajectory_format": COMPACT_FORMAT,
                        "editor_context_limits_bytes": {
                            "history": 65536,
                            "request": 262144,
                            "rollout": 98304,
                            "tool": 4096,
                        },
                    },
                },
            )
            failed, adopted, sealed = [], [], []
            for task in tasks:
                known_failure = arm != "base" and task == failed_task
                if known_failure:
                    tree = None
                    failed.append(task)
                else:
                    tree = store.put_tree({"answer.txt": f"{task}/{arm}"}).to_json()
                    adopted.append({"task_id": task})
                sealed.append({"task_id": task, "answer": tree})
                entry = {
                    "cohort": area,
                    "arm": arm,
                    "task": task,
                    "run": str(run),
                    "answer": tree,
                }
                entries.append(entry)
                n_passed = 1 if arm == "base" else 0 if known_failure else 2
                results.append(
                    {
                        **entry,
                        "status": "known_task_failure" if known_failure else "graded",
                        "n_criteria": 2,
                        "n_passed": n_passed,
                        "partial": n_passed / 2,
                        "all_pass": n_passed == 2,
                    }
                )
            _write_json(
                run / "sealed.json",
                {
                    "tasks": sealed,
                    "failed_tasks": failed,
                    "adopted": adopted,
                },
            )
            store.emit("execution.finished")
            store.emit("experiment.finished", status="completed", overhead={})
    _write_json(grades / "inputs.json", list(reversed(entries)))
    _write_json(grades / "results.json", list(reversed(results)))
    monkeypatch.setattr(
        report,
        "telemetry",
        lambda run, areas, *, grading: {"areas": list(areas), "grades": str(grading)},
    )
    monkeypatch.setattr(report, "render_telemetry", lambda data: ["## Fixture telemetry", ""])
    return root, order, entries, results


def _grade_args(root, areas, output, *, selected=True):
    args = [
        "--project",
        str(root.parent),
        "--specs",
        str(root / "specs"),
        "--output",
        str(output),
        "--provider-quota",
    ]
    if selected:
        args.append("--grade-selected")
    for area in areas:
        args.extend(("--cohort", f"{area}={root / area}"))
    return args


def _mixed_pair(root, area, resumes):
    base = root / area / "base"
    fresh = root / area / "h2-rear-k1" / "declaration.json"
    declaration = json.loads(fresh.read_text())
    declaration["execution"].update(NEW_VERSION)
    _write_json(fresh, declaration)
    events_path = base / "recurva/events.jsonl"
    events = [json.loads(line) for line in events_path.read_text().splitlines()]
    changed = [patch for patch, _ in resumes if patch is not None]
    if any(worked for _, worked in resumes):
        events[-1]["status"] = "cancelled"
        events_path.write_text("\n".join(json.dumps(event) for event in events) + "\n")
    store = Store(base / "recurva")
    remaining = sum(worked for _, worked in resumes)
    for _, worked in resumes:
        if worked:
            store.emit("experiment.resumed", models=MODEL_RESOURCES)
            store.emit("eval.finished")
            remaining -= 1
            status = "cancelled" if remaining else "completed"
            store.emit("experiment.finished", status=status, overhead={})
        else:
            store.emit("experiment.resumed", already_finished=True)
    if changed:
        (base / "transport-resumes.jsonl").write_text(
            "".join(json.dumps(patch) + "\n" for patch in changed)
        )


@pytest.mark.parametrize(("selected", "allow_mixed"), [(True, False), (True, True), (False, False)])
def test_grading_uses_exactly_the_registered_sealed_pairs(
    comparison,
    tmp_path,
    monkeypatch,
    selected,
    allow_mixed,
):
    root, order, entries, results = comparison
    first_area = order["order"][0].split("/", 1)[0]
    areas = sorted(order["within_domain_order"])
    if selected:
        areas = sorted(list(dict.fromkeys((first_area, *areas)))[:4])
    for area in order["within_domain_order"].keys() - set(areas):
        for arm in report.ARMS:
            (root / area / arm / "sealed.json").unlink()
            (root / "specs" / area / f"{area}-{arm}.spec.json").unlink()

    expected = [entry for entry in entries if entry["cohort"] in areas]
    selected_results = [row for row in results if row["cohort"] in areas]
    jobs = []

    def run_judge(command, **kwargs):
        assert Path(command[-2]).name == "offline_judge_worker.py"
        folder = Path(command[-1])
        job = json.loads((folder / "grade-input.json").read_text())
        row = selected_results[len(jobs)]
        assert job["provider_quota"] and job["task"] == row["task"]
        assert job["known_failure"] == (row["answer"] is None)
        if not job["known_failure"]:
            assert (folder / "output/answer.txt").read_text() == f"{row['task']}/{row['arm']}"
        _write_json(folder / "score.json", row)
        jobs.append(job)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(grade_pilot.subprocess, "run", run_judge)
    monkeypatch.setattr(grade_pilot, "audit_harnesses", lambda root: [])
    monkeypatch.setattr(grade_pilot, "audit_transfer", lambda root: {})
    output = tmp_path / "fresh-grades"
    official = root / "graded/inputs.json"
    official_before = official.read_bytes()
    args = _grade_args(root, areas, output, selected=selected)
    if allow_mixed:
        _mixed_pair(root, first_area, [(NEW_VERSION, True)])
        args.append("--allow-mixed-versions")
    grade_pilot.main(args)

    assert len(jobs) == 2 * sum(len(order["within_domain_order"][area]) for area in areas)
    assert json.loads((output / "inputs.json").read_text()) == expected
    assert json.loads((output / "results.json").read_text()) == selected_results
    assert list(json.loads((output / "paired-report.json").read_text())) == areas
    assert official.read_bytes() == official_before
    evidence = output / "execution-versions.json"
    if allow_mixed:
        provenance = json.loads(evidence.read_text())
        assert provenance["mixed_versions"] is True
        assert provenance["areas"][first_area] == {
            "mixed_versions": True,
            "shared_versions": [NEW_VERSION],
            "arms": {
                "base": {
                    "declared": OLD_VERSION,
                    "declared_worked": True,
                    "resumed": [NEW_VERSION],
                },
                "h2-rear-k1": {"declared": NEW_VERSION, "declared_worked": True, "resumed": []},
            },
        }
        assert "Mixed-version comparison" in (output / "paired-report.md").read_text()
    else:
        assert not evidence.exists()


@pytest.mark.parametrize(
    ("resumes", "message"),
    [
        ([(None, True)], "no shared execution version"),
        ([(NEW_VERSION, False)], "no recorded working resume"),
        ([({"source": NEW_VERSION["source"]}, True)], "no shared execution version"),
        (
            [
                ({"source": NEW_VERSION["source"]}, True),
                ({"operator_sources": NEW_VERSION["operator_sources"]}, True),
            ],
            "no shared execution version",
        ),
        ([(NEW_VERSION | {"endpoint": digest("changed")}, True)], "Invalid Harvey resume version"),
    ],
)
def test_mixed_pair_requires_recorded_exact_worked_version(comparison, resumes, message):
    root, order, _, _ = comparison
    area = next(iter(order["within_domain_order"]))
    _mixed_pair(root, area, resumes)

    with pytest.raises(ValueError, match=message):
        report.read_selected_seals(
            root.parent, root / "specs", {area: root / area}, allow_mixed_versions=True
        )


def test_mixed_pair_keeps_model_settings_and_full_comparison_strict(comparison):
    root, order, _, _ = comparison
    area = next(iter(order["within_domain_order"]))
    _mixed_pair(root, area, [(NEW_VERSION, True)])
    with pytest.raises(ValueError, match="arms used different execution settings"):
        report.read_selected_seals(root.parent, root / "specs", {area: root / area})
    with pytest.raises(ValueError, match="arms used different execution settings"):
        report.aggregate(root.parent, root)

    spec_path = root / "specs" / area / f"{area}-h2-rear-k1.spec.json"
    spec = json.loads(spec_path.read_text())
    spec["backend"]["solver_model"] = "different-model"
    _write_json(spec_path, spec)
    path = root / area / "h2-rear-k1/declaration.json"
    declaration = json.loads(path.read_text())
    declaration["execution"]["spec_digest"] = digest(spec)
    _write_json(path, declaration)
    with pytest.raises(ValueError, match="Spec uses different comparison settings"):
        report.read_selected_seals(
            root.parent, root / "specs", {area: root / area}, allow_mixed_versions=True
        )


def test_matching_declarations_do_not_hide_a_changed_resume(comparison):
    root, order, _, _ = comparison
    area = next(iter(order["within_domain_order"]))
    h2 = root / area / "h2-rear-k1/declaration.json"
    original = h2.read_bytes()
    _mixed_pair(root, area, [(NEW_VERSION, True)])
    h2.write_bytes(original)
    cohorts = {area: root / area}
    with pytest.raises(ValueError, match="different execution settings"):
        report.aggregate(root.parent, root)
    with pytest.raises(ValueError, match="different execution settings"):
        report.read_selected_seals(root.parent, root / "specs", cohorts)
    _, _, versions = report.read_selected_seals(
        root.parent, root / "specs", cohorts, allow_mixed_versions=True
    )
    assert versions["mixed_versions"]


@pytest.mark.parametrize("change", ["orders", "spec", "missing_manifest"])
def test_full_grading_checks_the_registered_plan_before_dispatch(comparison, monkeypatch, change):
    root, order, _, _ = comparison
    areas = list(order["within_domain_order"])
    output = root / "fresh"
    args = _grade_args(root, areas, output, selected=False)
    if change == "orders":
        path = root.parent / "downstreams/tasks/docs/harvey-harness2/stream-orders.json"
        path.write_bytes(path.read_bytes() + b"\n")
        message = "pinned SHA-256"
    elif change == "missing_manifest":
        (root / "specs/manifest.json").unlink()
        message = "requires a registered"
    else:
        # Even two internally consistent seals must follow the pinned order.
        area = areas[-1]
        for arm in report.ARMS:
            path = root / "specs" / area / f"{area}-{arm}.spec.json"
            spec = json.loads(path.read_text())
            spec["stream"]["task_ids"].reverse()
            spec["stream"]["order_digest"] = digest(spec["stream"]["task_ids"])
            _write_json(path, spec)
            declaration = root / area / arm / "declaration.json"
            decl = json.loads(declaration.read_text())
            decl["config"] = spec["stream"]
            decl["execution"]["spec_digest"] = digest(spec)
            _write_json(declaration, decl)
            seal_path = root / area / arm / "sealed.json"
            seal = json.loads(seal_path.read_text())
            seal["tasks"].reverse()
            _write_json(seal_path, seal)
        message = "differs from the registered order"
    monkeypatch.setattr(
        grade_pilot.subprocess, "run", lambda *a, **kw: pytest.fail("judge started")
    )
    with pytest.raises(ValueError, match=message):
        grade_pilot.main(args)
    assert not output.exists()


def test_invalid_order_is_rejected_before_preparing_specs_or_running_arms(comparison, monkeypatch):
    root, order, _, _ = comparison
    path = root.parent / "downstreams/tasks/docs/harvey-harness2/stream-orders.json"
    path.write_bytes(path.read_bytes() + b"\n")
    area = next(iter(order["within_domain_order"]))
    template = root / "specs" / area / f"{area}-base.spec.json"
    with pytest.raises(ValueError, match="pinned SHA-256"):
        prepare_test100.build_specs(root.parent, template, root / "new")
    assert not (root / "new").exists()
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_test100",
            "--project",
            str(root.parent),
            "--specs",
            str(root / "specs"),
            "--out",
            str(root / "new"),
            "--primary-env",
            "primary",
            "--second-env",
            "second",
        ],
    )
    monkeypatch.setattr(run_test100, "dotenv_values", lambda _: pytest.fail("read credentials"))
    with pytest.raises(ValueError, match="pinned SHA-256"):
        run_test100.main()


def test_run_test100_passes_mixed_flag_only_when_selected(comparison, monkeypatch):
    root, order, _, _ = comparison
    area = next(iter(order["within_domain_order"]))
    args = [
        "run_test100",
        "--project",
        str(root.parent),
        "--specs",
        str(root / "specs"),
        "--out",
        str(root),
        "--primary-env",
        "fake-primary",
        "--second-env",
        "fake-second",
        "--areas",
        area,
        "--graded-subdir",
        "selected-grades",
        "--allow-mixed-versions",
    ]
    monkeypatch.setattr(sys, "argv", args)
    commands = []
    monkeypatch.setattr(
        run_test100.subprocess,
        "run",
        lambda command, **_: commands.append(command) or SimpleNamespace(returncode=0),
    )
    with pytest.raises(SystemExit, match="2"):
        run_test100.main()
    assert commands == []

    args.append("--grade-selected")
    monkeypatch.setattr(
        run_test100,
        "dotenv_values",
        lambda _: {
            "OPENAI_API_KEY": "fixture",
            "SECOND_API_KEY": "fixture",
            "OPENAI_BASE_URL": "fixture",
        },
    )
    with pytest.raises(SystemExit, match="0"):
        run_test100.main()
    [command] = commands
    assert "examples.harvey.grade_pilot" in command
    assert "--grade-selected" in command
    assert "--allow-mixed-versions" in command


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("unknown_domain", "proper subset of registered test domains"),
        ("manifest", "fixed 100 test tasks across 24 areas"),
        ("missing_completion", "online arm is incomplete"),
        ("order", "differs from the registered order"),
        ("execution", "arms used different execution settings"),
        ("official_output", "separate from the sealed inputs and official grading"),
    ],
)
def test_selected_grading_validates_every_input_before_starting(
    comparison,
    tmp_path,
    monkeypatch,
    case,
    message,
):
    root, order, _, _ = comparison
    area = next(iter(order["within_domain_order"]))
    areas = [area]
    output = tmp_path / "grades"
    if case == "unknown_domain":
        areas.append("unknown")
    elif case == "manifest":
        path = root / "specs/manifest.json"
        manifest = json.loads(path.read_text())
        del manifest["areas"][area]
        _write_json(path, manifest)
    elif case == "missing_completion":
        (root / area / "h2-rear-k1/recurva/events.jsonl").unlink()
    elif case == "order":
        path = root / "specs" / area / f"{area}-base.spec.json"
        spec = json.loads(path.read_text())
        spec["stream"]["task_ids"].reverse()
        spec["stream"]["order_digest"] = digest(spec["stream"]["task_ids"])
        _write_json(path, spec)
    elif case == "execution":
        path = root / area / "h2-rear-k1/declaration.json"
        declaration = json.loads(path.read_text())
        declaration["execution"]["source"] = "different-execution-source"
        _write_json(path, declaration)
    elif case == "official_output":
        output = root / "graded/selected"

    def unexpected_judge(*args, **kwargs):
        pytest.fail("The judge must not start before the selected inputs are validated")

    monkeypatch.setattr(grade_pilot.subprocess, "run", unexpected_judge)
    with pytest.raises(ValueError, match=message):
        grade_pilot.main(_grade_args(root, areas, output))
    assert not output.exists()


def test_formal_aggregate_rejects_four_domain_grade_inputs(comparison, tmp_path):
    root, order, entries, _ = comparison
    areas = set(sorted(order["within_domain_order"])[:4])
    output = tmp_path / "graded-four-areas"
    output.mkdir()
    _write_json(output / "inputs.json", [row for row in entries if row["cohort"] in areas])
    with pytest.raises(ValueError, match="differ from the sealed 100-task comparison"):
        report.aggregate(root.parent, root, grades=output)


def test_cli_reports_fixed_task_weighted_pairing_and_both_intervals(comparison, tmp_path):
    root, order, _, _ = comparison
    output = tmp_path / "reports"
    report.main(["--project", str(root.parent), "--run", str(root), "--output", str(output)])
    data = json.loads((output / "test100-aggregate.json").read_text())
    markdown = (output / "test100-aggregate.md").read_text()
    svg = ElementTree.parse(output / report.FOREST_PLOT)
    overall = data["overall"]
    assert data["seed"] == 42
    assert data["grading_status"] == "complete"
    assert data["models"]["improver"] == "GLM-5.3"
    assert data["telemetry"]["grades"] == str(root / "graded")
    assert list(data["by_area"]) == sorted(order["within_domain_order"])
    assert overall["n"] == overall["n_paired"] == 100
    assert overall["arms"]["base"]["graded"] == 100
    assert overall["arms"]["h2-rear-k1"]["graded"] == 99
    assert overall["arms"]["h2-rear-k1"]["known_task_failure"] == 1
    assert overall["metrics"]["macro_partial"] == {
        "base": 0.5,
        "h2-rear-k1": 0.99,
        "delta": 0.49,
        "ci95": [0.47, 0.5],
    }
    assert overall["metrics"]["all_pass"] == {
        "base": 0.0,
        "h2-rear-k1": 0.99,
        "delta": 0.99,
        "ci95": [0.97, 1.0],
    }
    assert data["first_vs_later"]["first"]["n"] == 24
    assert data["first_vs_later"]["later"]["n"] == 76
    assert data["later_minus_first"]["n_areas"] == 24
    for metric in data["later_minus_first"]["metrics"].values():
        assert metric["delta"] == pytest.approx(1 / 24)
        assert metric["ci95"] == [0.0, 0.125]
    assert sum(row["n"] for row in data["by_position"].values()) == 100
    assert [row["task"] for row in data["tasks"]] == order["order"]
    assert sum(line.startswith("| `") for line in markdown.splitlines()) == 100
    assert "describe associations with position" in markdown
    assert "95% area-cluster CI (pp)" in markdown
    assert "Overall sensitivity to shared experience" in markdown
    assert "## Fixture telemetry" in markdown
    assert f"]({report.FOREST_PLOT})" in markdown
    assert len(svg.findall(".//svg:g[@class='area']", SVG_NS)) == 24


def test_missing_and_ungraded_preserve_the_fixed_denominator(comparison):
    _, order, entries, results = comparison
    results[0] = {**entries[0], "status": "ungraded"}
    missing = next(
        i
        for i, row in enumerate(results)
        if row["arm"] == "h2-rear-k1"
        and row["task"] != results[0]["task"]
        and row["status"] == "graded"
    )
    del results[missing]
    data = report.summarize(order, entries, results)
    assert data["grading_status"] == "incomplete"
    assert data["overall"]["n"] == 100
    assert data["overall"]["n_paired"] == 98
    assert data["overall"]["area_cluster_ci95"] == {"macro_partial": None, "all_pass": None}
    assert data["overall"]["arms"]["base"]["ungraded"] == 1
    assert data["overall"]["arms"]["h2-rear-k1"]["missing"] == 1
    assert data["overall"]["arms"]["h2-rear-k1"]["known_task_failure"] == 1
    for metric in data["overall"]["metrics"].values():
        assert metric == {**dict.fromkeys(report.ARMS), "delta": None, "ci95": None}
    for metric in data["later_minus_first"]["metrics"].values():
        assert metric == {"delta": None, "ci95": None}
    assert any(area["n"] == area["n_paired"] for area in data["by_area"].values())


def test_complete_arm_mean_survives_a_missing_grade_in_its_pair(comparison):
    _, order, entries, results = comparison
    data = report.summarize(order, entries, results[1:])
    assert data["overall"]["metrics"]["macro_partial"] == {
        "base": None,
        "h2-rear-k1": 0.99,
        "delta": None,
        "ci95": None,
    }


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("duplicate", "Duplicate Harvey row"),
        ("wrong_answer", "differs from its sealed answer"),
        ("wrong_criteria", "different criterion counts"),
        ("wrong_score", "Invalid grade"),
        ("missing_seal", "fixed paired denominator"),
    ],
)
def test_rejects_mismatched_grade_provenance(comparison, case, message):
    _, order, entries, results = comparison
    if case == "duplicate":
        results.append(results[0])
    elif case == "wrong_answer":
        results[0]["answer"] = results[1]["answer"]
    elif case == "wrong_criteria":
        results[0].update(n_criteria=4, n_passed=2)
    elif case == "wrong_score":
        results[0]["all_pass"] = True
    else:
        entries.pop()
    with pytest.raises(ValueError, match=message):
        report.summarize(order, entries, results)


def test_rejects_changed_order_even_when_the_spec_digest_is_updated(comparison):
    root, order, _, _ = comparison
    area = next(iter(order["within_domain_order"]))
    path = root / "specs" / area / f"{area}-base.spec.json"
    spec = json.loads(path.read_text())
    stream = spec["stream"]
    stream["task_ids"].reverse()
    stream["order_digest"] = digest(stream["task_ids"])
    _write_json(path, spec)
    with pytest.raises(ValueError, match="differs from the registered order"):
        report.aggregate(root.parent, root)


def test_checks_all_online_seals_before_reading_detached_grades(comparison):
    root, order, _, _ = comparison
    area = next(iter(order["within_domain_order"]))
    (root / area / "h2-rear-k1/recurva/events.jsonl").unlink()
    (root / "graded/inputs.json").unlink()
    with pytest.raises(ValueError, match="online arm is incomplete"):
        report.aggregate(root.parent, root)


def test_missing_store_is_not_recreated_by_the_aggregate(comparison, tmp_path):
    root, order, _, _ = comparison
    area = next(iter(order["within_domain_order"]))
    objects = root / area / "base/recurva/objects"
    objects.rename(tmp_path / "objects")
    with pytest.raises(ValueError, match="Expected a sealed online store"):
        report.aggregate(root.parent, root)
    assert not objects.exists()


def test_position_contrast_bootstraps_whole_areas_with_pooled_task_weights():
    by_area = {}
    for area, n, uplift in (("short", 2, 1), ("long", 4, 0)):
        by_area[area] = [
            {
                "arms": {
                    "base": {
                        "partial": 0,
                        "all_pass": False,
                        "delivered": True,
                        "status": "graded",
                    },
                    "h2-rear-k1": {
                        "partial": uplift,
                        "all_pass": bool(uplift),
                        "delivered": True,
                        "status": "graded",
                    },
                }
            }
            for _ in range(n)
        ]
    first = report._summarize([rows[0] for rows in by_area.values()])
    later = report._summarize([row for rows in by_area.values() for row in rows[1:]])
    _, contrast = report._area_bootstrap(by_area, first, later)
    # Repeated draws of one area yield zero. Mixed draws yield 1/4 - 1/2.
    assert contrast["metrics"] == {
        metric: {"delta": -0.25, "ci95": [-0.25, 0.0]} for metric in ("macro_partial", "all_pass")
    }


def test_forest_plot_places_paired_estimates_relative_to_zero_and_marks_missing():
    cases = (
        ("Risk-&-<law>", 2, 3, None, None),
        ("Positive", 3, 3, 0.12, [-0.01, 0.26]),
        ("Negative", 2, 2, -0.35, [-0.50, -0.22]),
        ("Point-only", 1, 1, 0.00, None),
    )
    data = {
        "seed": 42,
        "by_area": {
            area: {
                "n_paired": pairs,
                "n": count,
                "metrics": {"macro_partial": {"delta": delta, "ci95": ci}},
            }
            for area, pairs, count, delta, ci in cases
        },
    }
    svg = ElementTree.fromstring(report.render_area_forest(data))
    zero = float(svg.find(".//svg:line[@class='zero-line']", SVG_NS).attrib["x1"])
    areas = {
        row.find("svg:text", SVG_NS).text: row
        for row in svg.findall(".//svg:g[@class='area']", SVG_NS)
    }
    positive, negative = (
        float(areas[area].find("svg:circle[@class='estimate']", SVG_NS).attrib["cx"])
        for area in ("Positive", "Negative")
    )
    crossing = areas["Positive"].find("svg:line[@class='ci']", SVG_NS).attrib
    assert negative < zero < positive
    assert float(crossing["x1"]) < zero < float(crossing["x2"])
    assert (
        areas["Risk & <law>"].find("svg:text[@class='unavailable']", SVG_NS).text == "Unavailable"
    )
    assert areas["Risk & <law>"].find("svg:circle", SVG_NS) is None
    point_only = areas["Point only"]
    assert float(point_only.find("svg:circle", SVG_NS).attrib["cx"]) == zero
    assert point_only.find("svg:line", SVG_NS) is None


def test_overall_area_sensitivity_preserves_task_weights(comparison):
    _, order, entries, results = comparison
    for row in results:
        # Use the same paired shift within each area. The four largest areas gain.
        area = int(row["cohort"].split("-")[1])
        is_h2 = row["arm"] == "h2-rear-k1"
        passed = int(is_h2 == (area < 15))
        if row["status"] == "known_task_failure":
            # This synthetic comparison needs all tasks delivered.
            row["answer"] = {"fixture": True}
            row["status"] = "graded"
        row.update(n_criteria=5, n_passed=passed, partial=passed / 5, all_pass=False)
    entries = [
        {**entry, "answer": row["answer"]} for entry, row in zip(entries, results, strict=True)
    ]
    overall = report.summarize(order, entries, results)["overall"]
    primary = overall["metrics"]["macro_partial"]
    assert primary["delta"] == pytest.approx(0.056)
    assert primary["ci95"] == [0.02, 0.092]
    assert overall["area_cluster_ci95"]["macro_partial"] == [-0.024, 0.12233]
    assert overall["area_cluster_ci95"]["all_pass"] == [0.0, 0.0]
