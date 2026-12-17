"""Grade sealed Base/H2 Harvey answers with the detached LAB judge."""

import argparse
import json
import subprocess
from pathlib import Path

from .aggregate_test100 import ARMS, read_full_seals, read_selected_seals
from .harness_audit import audit as audit_harnesses
from .offline_outputs import collect, materialize
from .pilot_report import paired_report, render_markdown
from .transfer_audit import audit as audit_transfer


def _parse_cohorts(args):
    cohorts = {}
    if args.single is not None:
        cohorts["single"] = args.single
    if args.four is not None:
        cohorts["four"] = args.four
    for entry in args.cohort or ():
        if "=" not in entry:
            raise SystemExit(f"Expected --cohort NAME=PATH, got {entry!r}")
        name, path = entry.split("=", 1)
        name = name.strip()
        if not name or not path or name in cohorts:
            raise SystemExit("Expected distinct, nonempty cohort names and paths")
        cohorts[name] = Path(path)
    if not cohorts:
        raise SystemExit("Provide --single/--four and/or --cohort NAME=PATH")
    return cohorts


def _selected_test_inputs(args, cohorts, manifest):
    return _selected_test_comparison(args, cohorts, manifest)[0]


def _selected_test_comparison(args, cohorts, manifest):
    if not manifest or manifest.get("split") != "test":
        raise ValueError("--grade-selected requires a registered 100-task test manifest")
    if args.allow_reused_base:
        raise ValueError("--grade-selected requires matching execution identities")
    output = args.output.resolve()
    for path in [args.specs, *cohorts.values()]:
        root = path.resolve()
        if output.is_relative_to(root) or output.is_relative_to((root.parent / "graded").resolve()):
            raise ValueError(
                "--output must be separate from the sealed inputs and official grading"
            )

    return read_selected_seals(
        args.project,
        args.specs,
        cohorts,
        allow_mixed_versions=getattr(args, "allow_mixed_versions", False),
    )


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("project", "specs", "output"):
        p.add_argument("--" + arg, type=Path, required=True)
    p.add_argument("--single", type=Path, default=None)
    p.add_argument("--four", type=Path, default=None)
    p.add_argument(
        "--cohort",
        action="append",
        default=[],
        help="Additional cohort in NAME=PATH form (e.g. dev24=... or test100=...)",
    )
    p.add_argument(
        "--provider-quota", action="store_true", help="Use the actual gateway allowance for judging"
    )
    p.add_argument(
        "--grade-selected",
        action="store_true",
        help="Grade only the listed sealed domains of a registered 100-task test",
    )
    p.add_argument(
        "--allow-mixed-versions",
        action="store_true",
        help="Allow selected compact Base/H2 pairs with a shared recorded execution version",
    )
    p.add_argument(
        "--allow-reused-base",
        action="store_true",
        help="Allow pairing a sealed Base arm sharing solver/H0/image/judge settings",
    )
    args = p.parse_args(argv)
    if args.allow_mixed_versions and not args.grade_selected:
        p.error("--allow-mixed-versions requires --grade-selected")
    cohorts = _parse_cohorts(args)
    manifest_path = args.specs / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes()) if manifest_path.is_file() else None
    versions = None
    if args.grade_selected:
        inputs, _, versions = _selected_test_comparison(args, cohorts, manifest)
    elif manifest and manifest.get("split") == "test":
        if cohorts.keys() != manifest["areas"].keys():
            raise ValueError("All declared test domains must seal before grading")
        if args.allow_reused_base:
            raise ValueError("Full test grading requires matching execution identities")
        inputs, _, _ = read_full_seals(args.project, args.specs, cohorts)
    else:
        # A missing test manifest must not downgrade the run to an unregistered pilot.
        for area in cohorts:
            for arm in ARMS:
                path = args.specs / area / f"{area}-{arm}.spec.json"
                if json.loads(path.read_bytes()).get("split") == "test":
                    raise ValueError("Test grading requires a registered 100-task test manifest")
        inputs = collect(args.specs, cohorts, allow_reused_base=args.allow_reused_base)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "inputs.json").write_text(json.dumps(inputs, ensure_ascii=False))
    if versions is not None:
        (args.output / "execution-versions.json").write_text(json.dumps(versions, indent=2))
    team = Path(__file__).resolve().parents[2]
    rows = []
    for i, item in enumerate(inputs):
        cohort, arm = item["cohort"], item["arm"]
        cfg = json.loads((args.specs / cohort / f"{cohort}-{arm}.spec.json").read_text())["backend"]
        folder = (args.output / f"answer-{i:02d}").resolve()
        folder.mkdir()
        materialize(item, folder)
        job = {
            "team_source": str(team),
            "legacy_package": str(args.project.resolve() / "downstreams/tasks/src"),
            "backend": cfg,
            "task": item["task"],
            "known_failure": item["answer"] is None,
            "provider_quota": args.provider_quota,
        }
        (folder / "grade-input.json").write_text(json.dumps(job))
        with (folder / "grader.log").open("xb") as log:
            sub = subprocess.run(
                [
                    cfg["python"],
                    "-I",
                    "-B",
                    str(Path(__file__).with_name("offline_judge_worker.py")),
                    str(folder),
                ],
                stdout=log,
                stderr=log,
            )
        if sub.returncode:
            rows.append({**item, "status": "ungraded", "detail": str(folder / "grader.log")})
        else:
            scores = json.loads((folder / "score.json").read_text())
            rows.append(
                {
                    **item,
                    **{
                        k: scores[k]
                        for k in ("status", "partial", "all_pass", "n_criteria", "n_passed")
                    },
                }
            )
        (args.output / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2))
    report = paired_report(inputs, rows)
    (args.output / "paired-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2)
    )
    markdown = render_markdown(report)
    if versions is not None and versions["mixed_versions"]:
        heading, content = markdown.split("\n\n", 1)
        markdown = (
            f"{heading}\n\n"
            "**Mixed-version comparison.** See [execution versions](execution-versions.json) "
            "for declared, resumed, and shared versions by domain. "
            "The execution records establish overlap at the domain level.\n\n"
            f"{content}"
        )
    (args.output / "paired-report.md").write_text(markdown)
    mechanisms = {}
    for label, root in cohorts.items():
        h2 = root / "h2-rear-k1"
        mechanisms[label] = {
            "harness_edits": audit_harnesses(h2),
            "experience_reads": audit_transfer(h2),
        }
    (args.output / "mechanisms.json").write_text(
        json.dumps(mechanisms, ensure_ascii=False, indent=2)
    )
    if any(r["status"] == "ungraded" for r in rows):
        raise SystemExit("Offline grading incomplete; see results.json")


if __name__ == "__main__":
    main()
