import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from examples.harvey.offline_outputs import collect
from examples.harvey.run_pilot import accounting_module


def test_missing_arm_stops_before_output_or_judging(tmp_path):
    with pytest.raises(FileNotFoundError):
        collect(tmp_path, {"single": tmp_path / "single", "four": tmp_path / "four"})


@pytest.mark.parametrize("provider_quota", [False, True])
def test_pinned_offline_scorer_with_synthetic_criterion(tmp_path, provider_quota):
    package = os.getenv("RECURVA_HARVEY_TASK_PACKAGE")
    lab = os.getenv("RECURVA_HARVEY_LAB_SOURCE")
    if not lab or not package:
        pytest.skip("requires the pinned LAB checkout and task worker environment")
    project = Path(__file__).resolve().parents[3]
    source = tmp_path / "lab"
    shutil.copytree(
        Path(lab) / "evaluation",
        source / "evaluation",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    task = "fixture/synthetic"
    file = source / "tasks" / task / "task.json"
    file.parent.mkdir(parents=True)
    file.write_text(
        json.dumps(
            {
                "title": "Synthetic",
                "criteria": [
                    {
                        "id": "A",
                        "title": "Check fixture",
                        "match_criteria": "The answer contains F99",
                        "deliverables": ["answer.md"],
                    }
                ],
            }
        )
    )
    accounting = accounting_module(Path(package))
    ledger = tmp_path / "fixture.sqlite"
    if not provider_quota:
        accounting.BudgetLedger(ledger, 10_000_000)
    cfg = {
        "lab_root": str(source),
        "lab_inventory": {
            f.relative_to(source).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
            for f in source.rglob("*")
            if f.is_file()
        },
        "credentials": {"api_key_env": "FIXTURE_KEY", "base_url_env": "FIXTURE_URL"},
        "budget_ledger": str(ledger),
        "budget_micro_yuan": 10_000_000,
        "judge_model": "Kimi-K3",
        "limits": {"max_request_bytes": 500_000, "judge_max_output_tokens": 8192},
    }
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(req)
            body = json.dumps(
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(
                                    {"verdict": "pass", "reasoning": "fixture F99"}
                                ),
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 15, "completion_tokens": 5},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for failed in (False, True):
            folder = tmp_path / str(failed)
            (folder / "output").mkdir(parents=True)
            if not failed:
                (folder / "output/answer.md").write_text("F99")
            job = {
                "backend": cfg,
                "legacy_package": package,
                "team_source": str(project),
                "task": task,
                "known_failure": failed,
                "provider_quota": provider_quota,
            }
            (folder / "grade-input.json").write_text(json.dumps(job))
            subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    str(project / "examples/harvey/offline_judge_worker.py"),
                    str(folder),
                ],
                env={
                    **os.environ,
                    "FIXTURE_URL": f"http://127.0.0.1:{server.server_port}",
                    "FIXTURE_KEY": "test",
                },
                check=True,
                timeout=60,
            )
            score = json.loads((folder / "score.json").read_text())
            assert score["n_criteria"] == 1 and score["n_passed"] == int(not failed)
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
    if provider_quota:
        assert not ledger.exists()
    assert (
        len(requests) == 1
        and requests[0]["model"] == "Kimi-K3"
        and "F99" in requests[0]["messages"][0]["content"]
    )


def test_pilot_report_keeps_the_two_denominators_and_preserves_ungraded(monkeypatch):
    from examples.harvey import pilot_report

    monkeypatch.setattr(pilot_report, "online_usage", lambda root: {})
    rows = []
    for cohort, n in (("single", 1), ("four", 4)):
        for arm in ("base", "h2-rear-k1"):
            for idx in range(n):
                rows.append(
                    {
                        "cohort": cohort,
                        "arm": arm,
                        "task": f"d/{idx}",
                        "run": "unused",
                        "answer": "tree",
                        "status": "graded",
                        "partial": 0.5 if arm == "base" else 1.0,
                        "all_pass": arm != "base",
                        "n_criteria": 4,
                    }
                )
    rows[-1].update(status="known_task_failure", answer=None, partial=0.0, all_pass=False)
    report = pilot_report.paired_report(rows, rows)
    assert report["four"]["macro_partial_delta"] == 0.25
    assert report["single"]["macro_partial_delta"] == 0.5
    assert report["four"]["arms"]["h2-rear-k1"]["n_delivered"] == 3
    rows[-1]["status"] = "ungraded"
    report = pilot_report.paired_report(rows, rows)
    assert report["four"]["macro_partial_delta"] is None
    assert report["four"]["arms"]["h2-rear-k1"]["n_ungraded"] == 1


def test_pilot_report_supports_arbitrary_cohorts_by_area_ci_and_markdown(monkeypatch):
    from examples.harvey import pilot_report

    monkeypatch.setattr(pilot_report, "online_usage", lambda root: {})
    tasks = [
        ("corporate-ma/t1", 0.4, 0.8),
        ("corporate-ma/t2", 0.5, 0.9),
        ("intellectual-property/t3", 0.6, 0.7),
        ("banking-finance/t4", 0.5, 0.6),
    ]
    rows = []
    for arm in ("base", "h2-rear-k1"):
        for tid, base_s, h2_s in tasks:
            score = base_s if arm == "base" else h2_s
            rows.append(
                {
                    "cohort": "test100",
                    "arm": arm,
                    "task": tid,
                    "run": "unused",
                    "answer": "tree",
                    "status": "graded",
                    "partial": score,
                    "all_pass": score >= 0.9,
                    "n_criteria": 10,
                }
            )
    report = pilot_report.paired_report(rows, rows, bootstrap_resamples=500, seed=42)
    cohort = report["test100"]
    assert cohort["arms"]["base"]["n"] == 4
    assert abs(cohort["macro_partial_delta"] - 0.25) < 1e-9
    assert cohort["macro_partial_delta_ci95"] is not None
    lo, hi = cohort["macro_partial_delta_ci95"]
    assert 0.1 <= lo <= hi <= 0.4
    assert cohort["by_area"]["corporate-ma"]["n"] == 2
    assert abs(cohort["by_area"]["corporate-ma"]["macro_partial_delta"] - 0.4) < 1e-9
    md = pilot_report.render_markdown(report)
    assert "# Harvey LAB Paired Evaluation Report" in md
    assert "| test100 | 4 |" in md
    assert "| corporate-ma | 2 |" in md


def test_key_quota_provider_rotates_keys_and_fails_over_on_429(monkeypatch):
    import asyncio

    from examples.harvey.key_provider import KeyQuotaProvider

    for env_var in (
        "ALL_PROXY",
        "all_proxy",
        "HTTP_PROXY",
        "http_proxy",
        "HTTPS_PROXY",
        "https_proxy",
    ):
        monkeypatch.delenv(env_var, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")

    seen_auth = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            auth = self.headers.get("Authorization", "")
            seen_auth.append(auth)
            self.rfile.read(int(self.headers["Content-Length"]))
            if len(seen_auth) == 1:
                body = b'{"error": {"message": "TPM_LIMIT_EXCEEDED"}}'
                self.send_response(429)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = json.dumps(
                {
                    "model": "GLM-5.3",
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": "ok"},
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 2},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        prov = KeyQuotaProvider(
            byte_limit=100_000,
            model="GLM-5.3",
            base_url=f"http://127.0.0.1:{server.server_port}",
            api_key="key-alpha",
            api_keys=("key-alpha", "key-beta"),
            cooldown_s=60.0,
            stream=False,
            max_attempts=3,
            max_backoff_s=0.05,
        )
        assert "key-alpha" not in repr(prov) and "key-beta" not in repr(prov)
        r1 = asyncio.run(prov.chat([{"role": "user", "content": "hi"}]))
        r2 = asyncio.run(prov.chat([{"role": "user", "content": "hi2"}]))
        assert r1.attempts == 2 and r2.attempts == 1
        # After key-alpha hits 429, retry and subsequent call stay on healthy key-beta.
        assert seen_auth == ["Bearer key-alpha", "Bearer key-beta", "Bearer key-beta"]
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_failed_arm_keeps_its_original_journal(tmp_path):
    from examples.harvey.run_test100 import _prepare_resume_from_failure

    arm_dir = tmp_path / "area" / "base"
    ev_dir = arm_dir / "recurva"
    ev_dir.mkdir(parents=True)
    events = [
        {"seq": 1, "type": "experiment.started"},
        {"seq": 2, "type": "run.finished", "run": "harvey-task-2", "status": "completed"},
        {"seq": 3, "type": "execution.started", "run": "harvey-task-3"},
        {"seq": 4, "type": "execution.failed", "run": "harvey-task-3", "error": "HTTP 429"},
        {"seq": 5, "type": "experiment.finished", "status": "failed"},
    ]
    ev_file = ev_dir / "events.jsonl"
    ev_file.write_text("\n".join(json.dumps(e) for e in events) + "\n")
    original = ev_file.read_bytes()
    with pytest.raises(ValueError, match="cannot be resumed in place"):
        _prepare_resume_from_failure(arm_dir)
    assert ev_file.read_bytes() == original
    assert list(ev_dir.iterdir()) == [ev_file]


def test_key_quota_provider_captures_empty_sse_error_and_rotates(monkeypatch):
    import asyncio

    from examples.harvey.key_provider import KeyQuotaProvider

    for env_var in (
        "ALL_PROXY",
        "all_proxy",
        "HTTP_PROXY",
        "http_proxy",
        "HTTPS_PROXY",
        "https_proxy",
    ):
        monkeypatch.delenv(env_var, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")

    seen_auth = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen_auth.append(self.headers.get("Authorization", ""))
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            if len(seen_auth) == 1:
                body = b'data: {"error": {"message": "upstream busy"}}\n\n'
            else:
                body = (
                    b'data: {"model":"DeepSeek-V4.1-Flash-1017","choices":[{"index":0,'
                    b'"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'
                    b'data: {"model":"DeepSeek-V4.1-Flash-1017","choices":[],'
                    b'"usage":{"prompt_tokens":12,"completion_tokens":3}}\n\n'
                    b"data: [DONE]\n\n"
                )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        prov = KeyQuotaProvider(
            byte_limit=100_000,
            model="DeepSeek-V4.1-Flash-1017",
            base_url=f"http://127.0.0.1:{server.server_port}",
            api_key="key-alpha",
            api_keys=("key-alpha", "key-beta"),
            cooldown_s=15.0,
            concurrent_cooldown_s=3.0,
            stream=True,
            max_attempts=3,
            max_backoff_s=0.05,
        )
        resp = asyncio.run(prov.chat([{"role": "user", "content": "hi"}]))
        assert resp.attempts == 2
        assert seen_auth == ["Bearer key-alpha", "Bearer key-beta"]
        assert any("upstream busy" in e for e in resp.errors)
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
