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


with (REPO / "pyproject.toml").open("rb") as fh:
    package = tomllib.load(fh)["project"]


project = "Recurva"
author = "Recurva authors"
copyright = "2026, Recurva authors"  # noqa: A001
version = release = package["version"]

extensions = [
    "myst_parser",
    "sphinx_copybutton",
    "sphinxcontrib.mermaid",
]

source_suffix = {".rst": "restructuredtext", ".md": "markdown"}
root_doc = "index"
exclude_patterns = ["_build", "Thumbs.db", ".DS_Store"]
html_use_index = False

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

# Only the website build opts into the project homepage, blog and custom theme.
if tags.has("website"):  # noqa: F821 - Sphinx injects tags into conf.py.
    root_doc = "docs"
    exclude_patterns.append("index.rst")
    templates_path = ["_templates"]
    html_logo = "../../assets/Recurva-capital-color.png"
    html_favicon = "_static/recurva.svg"
    html_static_path = ["_static"]
    html_extra_path = ["../../assets/recurva-intro.mp4"]
    html_css_files = ["site.css", "docs.css"]
    html_additional_pages = {"index": "home.html", "blog/index": "blog.html"}
    html_context = {"repository": package["urls"]["Repository"], "license": package["license"]}
    html_theme_options["sticky_navigation"] = False
else:
    exclude_patterns.extend(["docs.rst", "blog/**", "citation.md"])


def _site_pages(app, pagename, templatename, context, doctree):
    """Keep the journal independent of the documentation navigation tree."""
    if pagename in html_additional_pages:
        posts = [
            {"page": page, "title": title.astext(), **app.env.metadata[page]}
            for page, title in app.env.titles.items()
            if page.startswith("blog/")
        ]
        context["posts"] = sorted(posts, key=lambda post: int(post["order"]), reverse=True)
    elif pagename.startswith("blog/"):
        return "post.html"


def setup(app):
    if app.tags.has("website"):
        app.connect("html-page-context", _site_pages)
