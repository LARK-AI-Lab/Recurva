"""Call the pinned LAB scorer in its original dependency environment."""

import asyncio
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace


async def grade(folder):
    job = json.loads((folder / "grade-input.json").read_text())
    cfg = job["backend"]
    sys.path[:0] = [job["legacy_package"], cfg["lab_root"], job["team_source"]]
    from gear_tasks.harvey import budget
    from gear_tasks.harvey.online.backend import verify_inventory
    from gear_tasks.harvey.online.worker import judge_sync

    pinned_path = f"tasks/{job['task']}/task.json"
    verify_inventory(
        cfg["lab_root"],
        {
            k: v
            for k, v in cfg["lab_inventory"].items()
            if k.startswith("evaluation/") or k == pinned_path
        },
    )
    if pinned_path not in cfg["lab_inventory"]:
        raise ValueError("Judge task outside pinned inventory")
    criteria = json.loads((Path(cfg["lab_root"]) / pinned_path).read_text())["criteria"]
    if not criteria:
        raise ValueError("Empty criterion list")
    if job["known_failure"]:
        return {
            "status": "known_task_failure",
            "n_criteria": len(criteria),
            "n_passed": 0,
            "partial": 0.0,
            "all_pass": False,
            "criteria_results": [],
        }
    # Load the standalone provider adapter directly alongside this worker script.
    if job.get("provider_quota"):
        path = Path(__file__).with_name("key_provider.py")
        provider_name, accounting_args = "KeyQuotaProvider", {}
    else:
        path = Path(__file__).with_name("pilot_provider.py")
        provider_name = "PilotProvider"
        accounting_args = {
            "accounting": budget,
            "ledger": budget.BudgetLedger(
                cfg["budget_ledger"], cfg["budget_micro_yuan"], require_existing=True
            ),
        }
    module = importlib.util.spec_from_file_location("harvey_judge_provider", path)
    adapter = importlib.util.module_from_spec(module)
    module.loader.exec_module(adapter)
    creds = cfg["credentials"]
    provider = getattr(adapter, provider_name)(
        model=cfg["judge_model"],
        **accounting_args,
        byte_limit=cfg["limits"]["max_request_bytes"],
        name="judge",
        base_url=os.environ[creds["base_url_env"]].rstrip("/"),
        api_key=os.environ[creds["api_key_env"]],
    )

    class Guard:
        async def create(self, *, model, messages, stream, **kwargs):
            if model != provider.model or stream:
                raise ValueError("Unexpected judge route")
            rsp = await provider.chat(
                messages, max_tokens=cfg["limits"]["judge_max_output_tokens"], **kwargs
            )
            with (folder / "judge-usage.jsonl").open("a") as out:
                out.write(
                    json.dumps(
                        {
                            "usage": rsp.usage,
                            "attempts": rsp.attempts,
                            "failed_s": rsp.failed_s,
                            "retry_wait_s": rsp.retry_wait_s,
                            "latency_s": rsp.latency_s,
                        }
                    )
                    + "\n"
                )
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        finish_reason=rsp.finish_reason,
                        message=SimpleNamespace(content=rsp.content),
                    )
                ]
            )

    result = await asyncio.to_thread(
        judge_sync,
        {"config": cfg, "task_id": job["task"], "folder": str(folder), "run_dir": str(folder)},
        Guard(),
        asyncio.get_running_loop(),
    )
    scores = result["scores"]
    rows = scores["criteria_results"]
    if [c["id"] for c in rows] != [c["id"] for c in criteria] or any(
        c["verdict"] not in ("pass", "fail") for c in rows
    ):
        raise ValueError("Incomplete detached criterion evaluation")
    return {**scores, "status": "graded", "all_pass": scores["n_passed"] == len(criteria)}


if __name__ == "__main__":
    dest = Path(sys.argv[1])
    result = asyncio.run(grade(dest))
    with (dest / "score.json").open("x") as out:
        json.dump(result, out, ensure_ascii=False)
