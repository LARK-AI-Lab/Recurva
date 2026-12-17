"""Locations of Harvey task data and run stores."""

import os
from pathlib import Path


def task_data_root(project: Path) -> Path:
    configured = os.environ.get("RECURVA_HARVEY_DATA_ROOT")
    if configured:
        return project / Path(configured).expanduser()
    runtime = project / ".runtime"
    default = runtime / "harvey-harness2-data"
    if default.exists():
        return default
    # Older checkouts used a dated data directory.
    legacy = [path for path in runtime.glob("harvey-harness2-data-*") if path.is_dir()]
    if len(legacy) > 1:
        raise ValueError("Multiple Harvey data directories; set RECURVA_HARVEY_DATA_ROOT")
    return legacy[0] if legacy else default


def store_path(run: Path) -> Path:
    """Keep reads and resumes on the original store when opening older runs."""
    current = run / "recurva"
    legacy = run / "gear"
    if not current.exists() and legacy.is_dir():
        return legacy
    return current
