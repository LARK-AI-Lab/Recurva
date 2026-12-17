"""Report one registered Harvey test order from sealed runs and detached grades."""

import argparse
import hashlib
import json
import math
import random
from collections import Counter, defaultdict
from html import escape
from pathlib import Path
from statistics import fmean

from examples.harvey.online.planner import digest
from examples.harvey.paths import store_path
from examples.harvey.team_experiment import SPLIT_SHA256

from .offline_outputs import collect, collect_with_versions
from .pilot_report import _bootstrap_ci95
from .test100_telemetry import render_telemetry, telemetry

ARMS = ("base", "h2-rear-k1")
METRICS = (("macro_partial", "partial"), ("all_pass", "all_pass"))
ORDERS_SHA256 = "d45949b40c4987bc39f286379879298f633cc45f7f0cd250a0c9aff0e7a036bb"
BOOTSTRAP_RESAMPLES = 2000
BOOTSTRAP_SEED = 0
FOREST_PLOT = "test100-area-forest.svg"


def _read_json(path, expected_sha=None):
    data = path.read_bytes()
    if expected_sha and hashlib.sha256(data).hexdigest() != expected_sha:
        raise ValueError(f"Source differs from its pinned SHA-256: {path.name}")
    return json.loads(data)


def registered_order(project, seed):
    """Verify the same split and task order before preparing, running or grading."""
    locks = project / "downstreams/tasks/docs/harvey-harness2"
    split = _read_json(locks / "split.lock.json", SPLIT_SHA256)
    registered = _read_json(locks / "stream-orders.json", ORDERS_SHA256)
    orders = [order for order in registered["orders"] if order["seed"] == seed]
    if len(orders) != 1 or type(seed) is not int:
        raise ValueError("Expected one registered test order in the run manifest")
    order = orders[0]
    test, dev = set(split["test"]), set(split["dev"])
    order_ids = order["order"]
    by_area = defaultdict(list)
    for task in order_ids:
        by_area[task.split("/", 1)[0]].append(task)
    if (
        len(order_ids) != 100
        or len(test) != 100
        or len(dev) != 24
        or test & dev
        or set(order_ids) != test
        or len(by_area) != 24
        or by_area != order["within_domain_order"]
    ):
        raise ValueError("Expected the fixed 100 test tasks across 24 areas")
    return order


def _fixed_plan(project, specs):
    manifest = _read_json(specs / "manifest.json")
    order = registered_order(project, manifest["seed"])
    by_area = order["within_domain_order"]
    if (
        manifest["split"] != "test"
        or manifest["total_tasks"] != 100
        or manifest["areas"] != {area: len(tasks) for area, tasks in by_area.items()}
    ):
        raise ValueError("Expected the fixed 100 test tasks across 24 areas")
    return order, by_area


def _comparison_models(specs, areas, by_area):
    shared_settings = None
    models = {}
    for area in areas:
        tasks = by_area[area]
        for arm in ARMS:
            spec = _read_json(specs / area / f"{area}-{arm}.spec.json")
            stream = spec.pop("stream")
            if (
                spec["split"] != "test"
                or stream.pop("arm") != arm
                or stream.pop("task_ids") != tasks
                or stream.pop("order_digest") != digest(tasks)
            ):
                raise ValueError(f"Spec differs from the registered order for {area}/{arm}")
            settings = digest({"spec": spec, "stream": stream})
            if shared_settings is not None and settings != shared_settings:
                raise ValueError(f"Spec uses different comparison settings for {area}/{arm}")
            if shared_settings is None:
                models = {
                    role: spec["backend"][f"{role}_model"]
                    for role in ("solver", "improver", "judge")
                }
            shared_settings = settings
    return models


def validate_run_specs(project, specs, areas):
    """Check online inputs before any arm has a store or dispatches work."""
    _, by_area = _fixed_plan(project, specs)
    _comparison_models(specs, areas, by_area)


def _read_seals(specs, cohorts, by_area, *, allow_mixed_versions=False):
    models = _comparison_models(specs, cohorts, by_area)
    for area, area_root in cohorts.items():
        for arm in ARMS:
            online = area_root / arm
            if not (store_path(online) / "objects").is_dir():
                raise ValueError(f"Expected a sealed online store for {area}/{arm}")
    if allow_mixed_versions:
        entries, versions = collect_with_versions(specs, cohorts)
        return entries, models, versions
    return collect(specs, cohorts), models, None


def read_full_seals(project, specs, cohorts):
    """Require the same comparison inputs for full grading and final reporting."""
    order, by_area = _fixed_plan(project, specs)
    if cohorts.keys() != by_area.keys():
        raise ValueError("All declared test domains must seal before grading")
    entries, models, _ = _read_seals(specs, cohorts, by_area)
    return entries, models, order


def read_selected_seals(project, specs, cohorts, *, allow_mixed_versions=False):
    """Validate a proper subset of the registered test and return answers and provenance."""
    _, by_area = _fixed_plan(project, specs)
    if not cohorts or not cohorts.keys() < by_area.keys():
        raise ValueError("--grade-selected requires a proper subset of registered test domains")
    return _read_seals(specs, cohorts, by_area, allow_mixed_versions=allow_mixed_versions)


def _index(entries):
    by_key = {}
    for row in entries:
        key = row["cohort"], row["arm"], row["task"]
        if key in by_key:
            raise ValueError(f"Duplicate Harvey row for {key}")
        by_key[key] = row
    return by_key


def _score(entry, row):
    delivered = entry["answer"] is not None
    status = "missing" if row is None else row["status"]
    result = {
        "delivered": delivered,
        "status": status,
        "partial": None,
        "all_pass": None,
        "n_criteria": None,
        "n_passed": None,
    }
    if row is None or status == "ungraded":
        return result
    expected_status = "graded" if delivered else "known_task_failure"
    n, passed = row.get("n_criteria"), row.get("n_passed")
    partial, all_pass = row.get("partial"), row.get("all_pass")
    if (
        status != expected_status
        or type(n) is not int
        or type(passed) is not int
        or not 0 <= passed <= n
        or n == 0
        or type(partial) not in (float, int)
        or not math.isclose(partial, passed / n, rel_tol=0, abs_tol=1e-9)
        or type(all_pass) is not bool
        or all_pass != (passed == n)
        or (not delivered and passed != 0)
    ):
        raise ValueError(f"Invalid grade for {entry['arm']}/{entry['task']}")
    return {
        **result,
        "partial": passed / n,
        "all_pass": all_pass,
        "n_criteria": n,
        "n_passed": passed,
    }


def _summarize(rows):
    n_paired = sum(all(row["arms"][arm]["partial"] is not None for arm in ARMS) for row in rows)
    complete = n_paired == len(rows)
    arms = {}
    for arm in ARMS:
        scores = [row["arms"][arm] for row in rows]
        statuses = Counter(score["status"] for score in scores)
        arms[arm] = {
            "delivered": sum(score["delivered"] for score in scores),
            **{
                status: statuses[status]
                for status in ("graded", "known_task_failure", "ungraded", "missing")
            },
        }

    metrics = {}
    for metric, field in METRICS:
        per_arm = {arm: [row["arms"][arm][field] for row in rows] for arm in ARMS}
        changes = (
            [right - left for left, right in zip(per_arm[ARMS[0]], per_arm[ARMS[1]], strict=True)]
            if complete
            else []
        )
        metrics[metric] = {
            **{
                arm: fmean(values) if values and None not in values else None
                for arm, values in per_arm.items()
            },
            "delta": fmean(changes) if changes else None,
            "ci95": _bootstrap_ci95(changes, resamples=BOOTSTRAP_RESAMPLES, seed=BOOTSTRAP_SEED),
        }
    return {"n": len(rows), "n_paired": n_paired, "arms": arms, "metrics": metrics}


def _percentile_ci95(draws):
    if len(draws) < 2:
        return None
    draws.sort()
    last = len(draws) - 1
    return [round(draws[int(p * last)], 6) for p in (0.025, 0.975)]


def _area_bootstrap(by_area, first, later):
    """Resample whole areas for overall sensitivity and the position contrast."""
    overall_ci = {}
    estimates = {}
    for metric, field in METRICS:
        first_delta = first["metrics"][metric]["delta"]
        later_delta = later["metrics"][metric]["delta"]
        overall_ci[metric] = None
        estimates[metric] = {"delta": None, "ci95": None}
        if first_delta is None or (later["n"] and later_delta is None):
            continue
        if later_delta is not None:
            estimates[metric]["delta"] = later_delta - first_delta
        if len(by_area) < 2:
            continue
        clusters = []
        for _, rows in sorted(by_area.items()):
            diffs = [row["arms"][ARMS[1]][field] - row["arms"][ARMS[0]][field] for row in rows]
            clusters.append((diffs[0], math.fsum(diffs[1:]), len(diffs) - 1))
        rng = random.Random(BOOTSTRAP_SEED)
        overall_draws, position_draws = [], []
        for _ in range(BOOTSTRAP_RESAMPLES):
            sampled = rng.choices(clusters, k=len(clusters))
            first_values, later_totals, later_counts = zip(*sampled, strict=True)
            n_later = sum(later_counts)
            # Pool tasks in the draw. A large area contributes more pairs.
            total = math.fsum(later_totals)
            overall_draws.append((math.fsum(first_values) + total) / (len(sampled) + n_later))
            if n_later:
                position_draws.append(total / n_later - fmean(first_values))
        overall_ci[metric] = _percentile_ci95(overall_draws)
        estimates[metric]["ci95"] = _percentile_ci95(position_draws)
    return overall_ci, {"n_areas": len(by_area), "metrics": estimates}


def summarize(order, sealed, results):
    """Pair only grades bound to the supplied sealed inputs."""
    expected = _index(sealed)
    expected_keys = {(task.split("/", 1)[0], arm, task) for task in order["order"] for arm in ARMS}
    if expected.keys() != expected_keys or len(expected_keys) != len(order["order"]) * len(ARMS):
        raise ValueError("Sealed inputs differ from the fixed paired denominator")
    actual = _index(results)
    for key, row in actual.items():
        entry = expected.get(key)
        if entry is None or any(
            field not in row or row[field] != value for field, value in entry.items()
        ):
            raise ValueError(f"Detached grade differs from its sealed answer for {key}")
    by_area, by_position, rows = defaultdict(list), defaultdict(list), []
    for task in order["order"]:
        area = task.split("/", 1)[0]
        scores = {}
        for arm in ARMS:
            key = area, arm, task
            scores[arm] = _score(expected[key], actual.get(key))
        counts = {score["n_criteria"] for score in scores.values()} - {None}
        if len(counts) > 1:
            raise ValueError(f"Paired grades used different criterion counts for {task}")
        position = len(by_area[area]) + 1
        row = {"task": task, "area": area, "position": position, "arms": scores}
        rows.append(row)
        by_area[area].append(row)
        by_position[position].append(row)
    overall = _summarize(rows)
    first = _summarize(by_position[1])
    later = _summarize([row for row in rows if row["position"] > 1])
    overall["area_cluster_ci95"], contrast = _area_bootstrap(by_area, first, later)
    return {
        "schema": "harvey.test100.aggregate/v1",
        "seed": order["seed"],
        "order_sha256": order["order_sha256"],
        "grading_status": "complete" if overall["n_paired"] == overall["n"] else "incomplete",
        "bootstrap": {"resamples": BOOTSTRAP_RESAMPLES, "seed": BOOTSTRAP_SEED},
        "overall": overall,
        "by_area": {area: _summarize(by_area[area]) for area in sorted(by_area)},
        "by_position": {str(pos): _summarize(by_position[pos]) for pos in sorted(by_position)},
        "first_vs_later": {"first": first, "later": later},
        "later_minus_first": contrast,
        "tasks": rows,
    }


def aggregate(project, root, specs=None, grades=None):
    """Read the registered specs, terminal online runs, and detached grade rows."""
    specs = specs if specs is not None else root / "specs"
    grades = grades if grades is not None else root / "graded"
    areas = _read_json(specs / "manifest.json")["areas"]
    cohorts = {area: root / area for area in sorted(areas)}
    sealed, models, order = read_full_seals(project, specs, cohorts)
    if _index(_read_json(grades / "inputs.json")) != _index(sealed):
        raise ValueError("Detached grader inputs differ from the sealed 100-task comparison")
    results_path = grades / "results.json"
    results = _read_json(results_path) if results_path.exists() else []
    report = summarize(order, sealed, results)
    report["models"] = models
    report["telemetry"] = telemetry(root, sorted(cohorts), grading=grades)
    return report


def _percent(value, *, signed=False):
    if value is None:
        return "—"
    return f"{100 * value:+.2f}" if signed else f"{100 * value:.2f}"


def _interval(values):
    if values is None:
        return "—"
    lo, hi = values
    return f"[{_percent(lo, signed=True)}, {_percent(hi, signed=True)}]"


def render_area_forest(report):
    """Render a standalone SVG of the paired Macro Partial differences by area."""
    areas = [
        (area, stats["n_paired"], stats["n"], stats["metrics"]["macro_partial"])
        for area, stats in sorted(report["by_area"].items())
    ]
    extent = max(
        (
            abs(value) * 100
            for _, _, _, stats in areas
            for value in (stats["delta"], *(stats["ci95"] or ()))
            if value is not None
        ),
        default=0,
    )
    bound = next(limit for limit in (10, 25, 50, 75, 100) if extent <= limit)
    width, center, half_axis = 1180, 650, 230
    coverage_x, detail_x = 400, 906
    row_top, row_pitch = 109, 28
    axis_y = row_top + row_pitch * len(areas)
    height = axis_y + 106
    seed = escape(str(report["seed"]))

    def axis_x(value):
        return f"{center + half_axis * value / bound:.2f}"

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-labelledby="plot-title plot-description" '
        'font-family="Arial, sans-serif" font-size="14">',
        '<title id="plot-title">Harvey LAB Macro Partial by practice area</title>',
        '<desc id="plot-description">Paired H2 minus Base percentage-point differences, '
        f"with 95% bootstrap intervals where available, for seed {seed}.</desc>",
        "<style>",
        "text{fill:#26354a}",
        ".headline{font-size:26px;font-weight:700;fill:#182a42}",
        ".subhead,.note,.tick-label{fill:#4c5e73}",
        ".column{font-size:13px;font-weight:700}.value,.tick-label{font-variant-numeric:tabular-nums}",
        ".stripe{fill:#f4f7fa}.grid{stroke:#d9e1eb}.zero-line{stroke:#40536e;stroke-width:1.5}",
        ".axis{stroke:#8293a8}.ci{stroke:#1c6284;stroke-width:2}.estimate{fill:#164e70}",
        ".unavailable{fill:#52647b;font-style:italic}",
        "</style>",
        f'<rect width="{width}" height="{height}" fill="#fff"/>',
        '<text class="headline" x="24" y="37">Harvey LAB · Macro Partial by practice area</text>',
        f'<text class="subhead" x="24" y="65">Base vs Harness² k=1 · seed {seed} · '
        "95% paired task bootstrap intervals</text>",
        '<text class="column" x="24" y="96">Practice area</text>',
        f'<text class="column" x="{coverage_x}" y="96" text-anchor="end">Pairs / N</text>',
        f'<text class="column" x="{detail_x}" y="96">Estimate [95% CI], pp</text>',
    ]
    for i in range(0, len(areas), 2):
        parts.append(
            f'<rect class="stripe" x="12" y="{row_top + row_pitch * i}" '
            f'width="{width - 24}" height="{row_pitch}"/>'
        )
    for tick in (-bound, -bound / 2, 0, bound / 2, bound):
        x = axis_x(tick)
        css = "zero-line" if tick == 0 else "grid"
        parts.append(f'<line class="{css}" x1="{x}" x2="{x}" y1="{row_top}" y2="{axis_y + 5}"/>')
        label = f"{tick:+g}" if tick else "0"
        parts.append(
            f'<text class="tick-label" x="{x}" y="{axis_y + 25}" text-anchor="middle">'
            f"{label}</text>"
        )
    left, right = axis_x(-bound), axis_x(bound)
    parts.append(f'<line class="axis" x1="{left}" x2="{right}" y1="{axis_y}" y2="{axis_y}"/>')

    for i, (area, paired, count, stats) in enumerate(areas):
        y = row_top + i * row_pitch + row_pitch // 2
        label = escape(area.replace("-", " "))
        delta, interval = stats["delta"], stats["ci95"]
        parts.extend(
            [
                '<g class="area">',
                f'<text x="24" y="{y + 5}">{label}</text>',
                f'<text class="value" x="{coverage_x}" y="{y + 5}" text-anchor="end">'
                f"{paired} / {count}</text>",
            ]
        )
        if delta is None:
            parts.append(f'<text class="unavailable" x="{detail_x}" y="{y + 5}">Unavailable</text>')
        else:
            if interval is not None:
                lo, hi = (axis_x(100 * value) for value in interval)
                parts.append(f'<line class="ci" x1="{lo}" x2="{hi}" y1="{y}" y2="{y}"/>')
                for x in (lo, hi):
                    parts.append(f'<line class="ci" x1="{x}" x2="{x}" y1="{y - 4}" y2="{y + 4}"/>')
            parts.append(f'<circle class="estimate" cx="{axis_x(100 * delta)}" cy="{y}" r="4.5"/>')
            ci = _interval(interval) if interval is not None else "· CI unavailable"
            parts.append(
                f'<text class="value" x="{detail_x}" y="{y + 5}">'
                f"{_percent(delta, signed=True)} {ci}</text>"
            )
        parts.append("</g>")

    parts.extend(
        [
            f'<text class="column" x="{center}" y="{axis_y + 52}" text-anchor="middle">'
            "Macro Partial difference (H2 − Base, percentage points)</text>",
            f'<text class="note" x="24" y="{axis_y + 85}">'
            "Each area uses its fixed task denominator. Areas with missing or ungraded pairs "
            "have unavailable estimates.</text>",
            "</svg>",
        ]
    )
    return "\n".join([*parts, ""])


def _metric_table(label, groups):
    lines = [
        f"| {label} | Paired / N | Macro Partial Base / H2 (%) | Δ (pp) | 95% CI (pp) | "
        "All-pass Base / H2 (%) | Δ (pp) | 95% CI (pp) |",
        "| --- | ---: | ---: | ---: | --- | ---: | ---: | --- |",
    ]
    for name, stats in groups.items():
        fields = [str(name), f"{stats['n_paired']} / {stats['n']}"]
        for metric, _ in METRICS:
            values = stats["metrics"][metric]
            fields.extend(
                [
                    " / ".join(_percent(values[arm]) for arm in ARMS),
                    _percent(values["delta"], signed=True),
                    _interval(values["ci95"]),
                ]
            )
        lines.append("| " + " | ".join(fields) + " |")
    return lines


def render_markdown(report):
    overall = report["overall"]
    models = report["models"]
    contrast = report["later_minus_first"]
    lines = [
        f"# Harvey LAB test comparison · seed {report['seed']}",
        "",
        f"{overall['n']} fixed test tasks across {len(report['by_area'])} practice areas. "
        "Both arms use the same within-area order. This report covers one registered seed.",
        "",
        f"Solver {models['solver']}, improver {models['improver']}, "
        f"detached judge {models['judge']}. Grading is {report['grading_status']}.",
        "",
        "## Overall",
        "",
        *_metric_table("Scope", {"All tasks": overall}),
        "",
        "| Arm | Delivered | Graded | Known task failures | Ungraded | Missing grade rows |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for arm in ARMS:
        counts = overall["arms"][arm]
        fields = [
            counts[k] for k in ("delivered", "graded", "known_task_failure", "ungraded", "missing")
        ]
        lines.append("| " + " | ".join([arm, *map(str, fields)]) + " |")
    lines.extend(
        [
            "",
            "Known task failures contribute zero. Missing grade rows and judge failures leave "
            "the affected fixed-denominator means and paired deltas unavailable.",
            "Macro Partial weights tasks equally. All-pass counts tasks that pass every criterion.",
            "The 95% intervals resample paired task deltas "
            f"for {report['bootstrap']['resamples']:,} draws within each group. "
            "Intervals require at least two complete pairs and use the observed seed.",
            "",
            "### Overall sensitivity to shared experience",
            "",
            "Tasks within a practice area can share lessons. This sensitivity analysis "
            "resamples whole areas with replacement and weights each paired task equally. "
            "It uses the same overall differences and requires complete grades and at least "
            "two areas.",
            "",
            "| Metric | Overall difference (pp) | 95% area-cluster CI (pp) |",
            "| --- | ---: | --- |",
            *(
                f"| {label} | {_percent(overall['metrics'][metric]['delta'], signed=True)} | "
                f"{_interval(overall['area_cluster_ci95'][metric])} |"
                for metric, label in (("macro_partial", "Macro Partial"), ("all_pass", "All-pass"))
            ),
            "",
            "## Practice areas",
            "",
            f"[Download the Macro Partial forest plot (SVG)]({FOREST_PLOT})",
            "",
            *_metric_table("Area", report["by_area"]),
            "",
            "## Position within each practice area",
            "",
            "Position refers to the registered order within a practice area. The comparisons "
            "describe associations with position. Each position can contain different tasks "
            "and practice areas. Estimating an effect of experience requires a separate control.",
            "",
            *_metric_table(
                "Group",
                {
                    "First task": report["first_vs_later"]["first"],
                    "Later tasks": report["first_vs_later"]["later"],
                },
            ),
            "",
            "The later-minus-first contrast subtracts the paired H2 uplift on first tasks "
            f"from the uplift on later tasks. Its interval resamples {contrast['n_areas']} "
            "practice areas with their complete sequences and weights tasks equally "
            "within each position group.",
            "",
            "| Metric | Later uplift − first uplift (pp) | 95% area-cluster CI (pp) |",
            "| --- | ---: | --- |",
            *(
                f"| {label} | {_percent(contrast['metrics'][metric]['delta'], signed=True)} | "
                f"{_interval(contrast['metrics'][metric]['ci95'])} |"
                for metric, label in (("macro_partial", "Macro Partial"), ("all_pass", "All-pass"))
            ),
            "",
            *_metric_table("Position", report["by_position"]),
            "",
            *render_telemetry(report["telemetry"]),
            "",
            "## Task results",
            "",
            "| Task | Area position | Partial Base / H2 (%) | Δ (pp) | "
            "All-pass Base / H2 | Δ (pp) | Status Base / H2 |",
            "| --- | ---: | ---: | ---: | --- | ---: | --- |",
        ]
    )
    for row in report["tasks"]:
        base, h2 = (row["arms"][arm] for arm in ARMS)
        fields = [f"`{row['task']}`", str(row["position"])]
        for field in ("partial", "all_pass"):
            left, right = base[field], h2[field]
            if field == "partial":
                values = [_percent(left), _percent(right)]
            else:
                labels = {None: "—", True: "yes", False: "no"}
                values = [labels[left], labels[right]]
            delta = right - left if left is not None and right is not None else None
            fields.extend([" / ".join(values), _percent(delta, signed=True)])
        fields.append(f"{base['status']} / {h2['status']}")
        lines.append("| " + " | ".join(fields) + " |")
    return "\n".join([*lines, ""])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("project", "run", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--specs", type=Path, help="Defaults to RUN/specs")
    parser.add_argument("--grades", type=Path, help="Defaults to RUN/graded")
    args = parser.parse_args(argv)
    report = aggregate(args.project, args.run, args.specs, args.grades)
    markdown = render_markdown(report)
    forest = render_area_forest(report)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "test100-aggregate.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (args.output / "test100-aggregate.md").write_text(markdown, encoding="utf-8")
    (args.output / FOREST_PLOT).write_text(forest, encoding="utf-8")


if __name__ == "__main__":
    main()
