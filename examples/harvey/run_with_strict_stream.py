"""Run a fresh Harvey arm with terminal SSE validation and safe retries."""

import argparse
import asyncio
import hashlib
import importlib.util
from pathlib import Path

from examples.harvey.team_experiment import HarveyExperiment

from .strict_stream_provider import TRANSPORT, StrictStreamProvider


def _experiment(*args, execution_identity, **kwargs):
    wrapper = Path(__file__)
    sources = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (wrapper, wrapper.with_name("strict_stream_provider.py"))
    }
    identity = {
        **execution_identity,
        "model_transport": TRANSPORT,
        "operator_sources": {**execution_identity["operator_sources"], **sources},
    }
    return HarveyExperiment(*args, execution_identity=identity, **kwargs)


def _runner():
    # Bind only this private copy. Existing processes and the legacy entry
    # point retain their exact original provider and source identity.
    path = Path(__file__).with_name("run_with_key.py")
    spec = importlib.util.spec_from_file_location(f"{__package__}._strict_stream_runner", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.KeyQuotaProvider = StrictStreamProvider
    module.HarveyExperiment = _experiment
    return module.run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("project", "spec", "run"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--split", choices=("dev", "test"), default=None)
    parser.add_argument("--context-profile", choices=("compact", "author", "legacy"), default=None)
    args = parser.parse_args()
    asyncio.run(
        _runner()(
            args.project,
            args.spec,
            args.run,
            context_profile=args.context_profile,
            split=args.split,
        )
    )


if __name__ == "__main__":
    main()
