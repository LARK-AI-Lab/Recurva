"""Coordinate paired Harvey Base/H2 runs and offline grading across 24 areas."""

import argparse
import concurrent.futures
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from dotenv import dotenv_values

from examples.harvey.aggregate_test100 import validate_run_specs
from examples.harvey.paths import store_path


def _is_sealed(run_dir: Path) -> bool:
    if not (run_dir / "sealed.json").is_file():
        return False
    ev_file = store_path(run_dir) / "events.jsonl"
    if not ev_file.is_file():
        return False
    lines = [line for line in ev_file.read_text().splitlines() if line.strip()]
    if not lines:
        return False
    # Reopening a terminal Recurva run can materialize a missing seal from its
    # stored result. The runtime then appends only this no-op resume event.
    for line in reversed(lines):
        event = json.loads(line)
        if event.get("type") == "experiment.resumed" and event.get("already_finished") is True:
            continue
        return event.get("type") == "experiment.finished" and event.get("status") == "completed"
    return False


def _remaining_arms(root, areas):
    return [
        (area, arm)
        for area in areas
        for arm in ("base", "h2-rear-k1")
        if not _is_sealed(root / area / arm)
    ]


def _wait_for_pid(pid: int, start_before=None):
    while True:
        if start_before is not None and time.time() >= start_before:
            return
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(10)


def _prepare_resume_from_failure(arm_dir: Path) -> bool:
    """Use native resume for an intact run. A failed arm cannot be resumed in place."""
    ev_file = store_path(arm_dir) / "events.jsonl"
    if not ev_file.is_file() or _is_sealed(arm_dir):
        return False
    raw_lines = [line for line in ev_file.read_text().splitlines() if line.strip()]
    if not raw_lines:
        return False
    events = [json.loads(line) for line in raw_lines]
    if any(e.get("type") in ("execution.failed", "eval.failed", "run.error") for e in events):
        raise ValueError("Failed Harvey arm cannot be resumed in place")
    return True


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project", type=Path, required=True)
    p.add_argument("--specs", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--wait-pid", type=int, default=None)
    p.add_argument(
        "--start-before", type=int, help="Latest allowed start time, as a Unix timestamp"
    )
    p.add_argument("--primary-env", type=Path, required=True)
    p.add_argument("--second-env", type=Path, required=True)
    p.add_argument("--areas", nargs="+")
    grading = p.add_mutually_exclusive_group()
    grading.add_argument("--grade-selected", action="store_true")
    p.add_argument("--allow-mixed-versions", action="store_true")
    grading.add_argument("--skip-grade", action="store_true", help="Run online arms only")
    p.add_argument("--graded-subdir", help="Default: graded-selected for subsets, graded otherwise")
    args = p.parse_args()
    if args.allow_mixed_versions and not args.grade_selected:
        p.error("--allow-mixed-versions requires --grade-selected")
    if args.workers < 1:
        p.error("--workers must be positive")
    if args.graded_subdir and (
        Path(args.graded_subdir).name != args.graded_subdir or args.graded_subdir == ".."
    ):
        p.error("--graded-subdir must be a directory name under --out")

    if args.wait_pid is not None:
        print(f"Waiting for PID {args.wait_pid} before launching test100...", flush=True)
        _wait_for_pid(args.wait_pid, args.start_before)
    if args.start_before is not None and time.time() >= args.start_before:
        print("The requested start window has ended.", flush=True)
        return

    project = args.project.resolve()
    repo = Path(__file__).resolve().parents[2]
    specs = args.specs.resolve()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)

    manifest = json.loads((specs / "manifest.json").read_text())
    all_areas = sorted(manifest["areas"])
    areas = args.areas if args.areas else all_areas
    if len(set(areas)) != len(areas) or set(areas) - set(all_areas):
        p.error("--areas must name distinct domains from the test manifest")
    if args.grade_selected and len(areas) == len(all_areas):
        p.error("--grade-selected requires a proper subset of registered test domains")
    if args.grade_selected and args.graded_subdir == "graded":
        p.error("--grade-selected requires a separate output directory")

    validate_run_specs(project, specs, areas)
    cfg1 = dotenv_values(args.primary_env)
    cfg2 = dotenv_values(args.second_env)
    key1 = cfg1["OPENAI_API_KEY"].strip()
    key2 = cfg2["SECOND_API_KEY"].strip()
    base_url = cfg1["OPENAI_BASE_URL"].strip()

    env = dict(
        os.environ,
        PYTHONPATH=str(repo),
        RSI_LAB_API_KEY=key2,
        RSI_LAB_API_KEY_POOL=f"{key1},{key2}",
        RSI_LAB_BASE_URL=base_url,
    )

    lock = threading.Lock()
    progress = out / "progress.json"
    status = json.loads(progress.read_bytes()) if progress.is_file() else {}
    for area in all_areas:
        row = status.setdefault(area, {})
        for arm in ("base", "h2-rear-k1"):
            if _is_sealed(out / area / arm):
                row[arm] = "sealed"
            elif area in areas or arm not in row:
                row[arm] = "pending"

    def save_status():
        with lock:
            temp = progress.with_suffix(".tmp")
            temp.write_text(json.dumps(status, ensure_ascii=False, indent=2))
            temp.replace(progress)

    def run_area(area: str):
        area_dir = out / area
        area_dir.mkdir(parents=True, exist_ok=True)
        for arm in ("base", "h2-rear-k1"):
            arm_dir = area_dir / arm
            if _is_sealed(arm_dir):
                with lock:
                    status[area][arm] = "sealed"
                save_status()
                continue
            with lock:
                status[area][arm] = "running"
            save_status()
            try:
                resume = _prepare_resume_from_failure(arm_dir)
            except ValueError as error:
                print(f"[{area}/{arm}] {error}", flush=True)
                with lock:
                    status[area][arm] = "recovery_required"
                save_status()
                return area, arm, 1
            cmd = [
                sys.executable,
                "-m",
                "examples.harvey.run_with_key",
                "--project",
                str(project),
                "--spec",
                str(specs / area / f"{area}-{arm}.spec.json"),
                "--run",
                str(arm_dir),
                "--context-profile",
                "compact",
                "--split",
                "test",
            ]
            if resume:
                cmd.append("--resume")
            log_path = area_dir / f"{arm}.log"
            with log_path.open("ab") as log:
                proc = subprocess.run(cmd, cwd=repo, env=env, stdout=log, stderr=log)
            ok = proc.returncode == 0 and _is_sealed(arm_dir)
            with lock:
                status[area][arm] = "sealed" if ok else f"failed(rc={proc.returncode})"
            save_status()
            if not ok:
                return area, arm, proc.returncode or 1
        return area, "done", 0

    save_status()
    failures = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = [pool.submit(run_area, area) for area in areas]
        for fut in concurrent.futures.as_completed(futs):
            area, arm, rc = fut.result()
            print(f"[{area}] {arm} rc={rc}", flush=True)
            if rc != 0:
                failures.append((area, arm, rc))

    if failures:
        print(f"Incomplete areas ({len(failures)}): {failures}", flush=True)
        sys.exit(1)

    if args.skip_grade:
        return
    grade_areas = areas if args.grade_selected else all_areas
    missing = _remaining_arms(out, grade_areas)
    if missing:
        print(f"Selected areas completed; waiting for {len(missing)} other arm seals.", flush=True)
        return

    subdir = args.graded_subdir or ("graded-selected" if args.grade_selected else "graded")
    graded_dir = out / subdir
    grade_cmd = [
        sys.executable,
        "-m",
        "examples.harvey.grade_pilot",
        "--provider-quota",
        "--project",
        str(project),
        "--specs",
        str(specs),
        "--output",
        str(graded_dir),
    ]
    if args.grade_selected:
        grade_cmd.append("--grade-selected")
    if args.allow_mixed_versions:
        grade_cmd.append("--allow-mixed-versions")
    for area in grade_areas:
        grade_cmd.extend(["--cohort", f"{area}={out / area}"])
    with (out / f"{subdir}.log").open("wb") as log:
        rc = subprocess.run(grade_cmd, cwd=repo, env=env, stdout=log, stderr=log).returncode
    sys.exit(rc)


if __name__ == "__main__":
    main()
