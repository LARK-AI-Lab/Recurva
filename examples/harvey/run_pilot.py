"""Run a Harvey development arm against an existing budget ledger."""

import argparse
import asyncio
import hashlib
import importlib.util
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from .lab_executor import LabExecutor
from .online.planner import StreamConfig, digest
from .paths import task_data_root
from .pilot_provider import PilotProvider
from .team_experiment import HarveyExperiment, actor_tasks

MAX_BUDGET_MICRO_YUAN = 500_000_000


def _open_ledger(accounting, cfg):
    budget = cfg["budget_micro_yuan"]
    if type(budget) is not int or not 0 < budget <= MAX_BUDGET_MICRO_YUAN:
        raise ValueError(
            f"budget_micro_yuan must be an integer between 1 and {MAX_BUDGET_MICRO_YUAN}"
        )
    return accounting.BudgetLedger(cfg["budget_ledger"], budget, require_existing=True)


def accounting_module(package):
    path = package / "gear_tasks/harvey/budget.py"
    spec = importlib.util.spec_from_file_location("pilot_accounting", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_HARVEY_RUNTIME_FILES = (
    "__init__.py",
    "author_prompts.py",
    "author_trajectory.py",
    "lab_executor.py",
    "lab_worker.py",
    "paths.py",
    "pilot_provider.py",
    "run_pilot.py",
    "team_experiment.py",
)


def source_hashes(package):
    repo = Path(__file__).resolve().parents[2]
    harvey_dir = Path(__file__).resolve().parent
    paths = [
        *(harvey_dir / name for name in _HARVEY_RUNTIME_FILES),
        *sorted((harvey_dir / "online").rglob("*.py")),
        *sorted((repo / "recurva").rglob("*.py")),
    ]
    legacy = package / "gear_tasks/harvey"
    old = [
        legacy / name
        for name in (
            "budget.py",
            "online/worker.py",
            "online/vm_transport.py",
            "online/backend.py",
            "online/protocol.py",
        )
    ]
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths + old}


async def run(args):
    project = args.project.resolve()
    package = project / "downstreams/tasks/src"
    spec = json.loads(args.spec.read_text())
    cfg = spec["backend"]
    stream = StreamConfig(**{**spec["stream"], "task_ids": tuple(spec["stream"]["task_ids"])})
    tasks = actor_tasks(
        stream,
        task_data_root(project),
        project / "downstreams/tasks/docs/harvey-harness2/split.lock.json",
        "dev",
    )
    accounting = accounting_module(package)
    ledger = _open_ledger(accounting, cfg)
    creds = cfg["credentials"]
    base = os.environ[creds["base_url_env"]].rstrip("/")
    endpoint = urlsplit(base)
    if (
        endpoint.scheme != "https"
        or not endpoint.hostname
        or endpoint.username
        or endpoint.password
        or endpoint.query
        or endpoint.fragment
    ):
        raise ValueError("Expected HTTPS Harvey model gateway")
    limits = cfg["limits"]
    models = {
        role: PilotProvider(
            ledger=ledger,
            accounting=accounting,
            byte_limit=limits["max_request_bytes"],
            model=cfg[f"{role}_model"],
            name=role,
            base_url=base,
            api_key=os.environ[creds["api_key_env"]],
            stream=True,
            first_byte_timeout_s=limits["request_timeout_seconds"],
        )
        for role in ("solver", "improver")
    }
    executor = LabExecutor(args.run / "attempts", cfg, package)
    identity = {
        "substrate": "lab-podman",
        "spec_digest": digest(spec),
        "source": digest(source_hashes(package)),
        "endpoint": digest(base),
    }
    experiment = HarveyExperiment(
        args.run, stream, spec["h0"], tasks, executor, execution_identity=identity
    )
    seal = await experiment.run(models=models, resume=args.resume)
    print(
        json.dumps(
            {
                "task_count": len(seal["tasks"]),
                "failed_tasks": seal["failed_tasks"],
                "adopted": len(seal["adopted"]),
                "experiences": len(seal["experiences"]),
            }
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("project", "spec", "run"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
