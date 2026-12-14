"""Sphinx configuration for the Recurva documentation site.

    make docs          # build to docs/source_en/_build/html
    make docs-clean    # remove the build directory

The site is prose only: there is no autodoc, so the package does not need to be
importable to build these docs. API signatures are written by hand in
guides/api-reference.md and checked against the live objects.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _version() -> str:
    """Read the single source of truth rather than repeating it here."""
    with (REPO / "pyproject.toml").open("rb") as fh:
        return str(tomllib.load(fh)["project"]["version"])


project = "Recurva"
author = "Recurva authors"
copyright = "2026, Recurva authors"  # noqa: A001
version = release = _version()

extensions = [
    "myst_parser",
    "sphinx_copybutton",
    "sphinxcontrib.mermaid",
]

source_suffix = {".rst": "restructuredtext", ".md": "markdown"}
root_doc = "index"
exclude_patterns = ["_build", "Thumbs.db", ".DS_Store"]
templates_path = ["_templates"]

# Markdown: tables, maths and ::: fences, plus heading anchors so pages can
# link to a section of another page.
myst_enable_extensions = ["amsmath", "dollarmath", "colon_fence", "deflist"]
myst_heading_anchors = 3

html_theme = "sphinx_rtd_theme"
html_title = f"Recurva {version}"
html_static_path: list[str] = []
html_theme_options = {
    "navigation_depth": 3,
    "collapse_navigation": True,
    "titles_only": False,
}

# Strip the prompt when copying a snippet, so shell and REPL blocks paste cleanly.
copybutton_prompt_text = r">>> |\.\.\. |\$ "
copybutton_prompt_is_regexp = True
