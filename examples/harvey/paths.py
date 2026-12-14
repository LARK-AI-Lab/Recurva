"""Location of the runtime store within a Harvey run."""

from pathlib import Path


def store_path(run: Path) -> Path:
    """Keep reads and resumes on the original store when opening older runs."""
    current = run / "recurva"
    legacy = run / "gear"
    if not current.exists() and legacy.is_dir():
        return legacy
    return current
