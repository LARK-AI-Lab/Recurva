"""Run a Harness^2-plus variant; everything except the variant's one change is examples.harness2.

    .venv/bin/python -m examples.harness2.plus.run --variant P1 \\
        --out <dir>/P1 --category all
"""

from __future__ import annotations

import argparse

from examples.harness2 import run as base_run

from .variants import p1, p2

VARIANTS = {"P1": p1.make_definitions, "P2": p2.make_definitions}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--variant", choices=VARIANTS, required=True)
    args, rest = parser.parse_known_args()
    base_run.main(
        VARIANTS[args.variant],
        launcher=("-m", "examples.harness2.plus.run", "--variant", args.variant),
        argv=rest,
    )


if __name__ == "__main__":
    main()
