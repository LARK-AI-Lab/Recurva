# Recurva website

The homepage, blog and documentation share one Sphinx build. Edit the source
here, not the generated HTML on `gh-pages`.

Only the website build uses the Sphinx tag `website`. It serves the guide at
`docs.html`, the target of the README badge. A plain Sphinx build uses the
original `index.rst` and documentation theme. Both read the same Markdown.

| Change | Source |
| --- | --- |
| Homepage | [home.html](source_en/_templates/home.html) |
| Navigation and page layouts | [Templates](source_en/_templates/) |
| Blog articles | [Markdown posts](source_en/blog/) |
| Documentation sidebar | [docs.rst](source_en/docs.rst) |
| Quick start and examples | [Get started](source_en/get-started/) and [Examples](source_en/examples/) |
| Styles, fonts, icons and animation | [Static assets](source_en/_static/) |
| Logo and video | [Shared assets](../assets/) |

## Local preview

From the repository root, create a virtual environment if needed, then run:

```sh
python3.12 -m venv .venv
make docs-deps
make docs
.venv/bin/python -m http.server 8000 --bind 127.0.0.1 --directory docs/source_en/_build/html
```

Open [the homepage](http://127.0.0.1:8000/), [blog](http://127.0.0.1:8000/blog/)
or [docs](http://127.0.0.1:8000/docs.html). Run `make docs` after edits. It
checks Sphinx warnings, local links and anchors. The runtime is not required.

## GitHub Pages

The [Pages workflow](../.github/workflows/pages.yml) builds the static site
for pull requests that touch site inputs. Only pushes to `main` and manual
runs on `main` publish it. A failed build or link check blocks deployment.
The workflow uploads the generated files directly; it does not commit HTML
back to the repository.

To reproduce that build, install Mermaid CLI 11.12.0 (`mmdc`) with Chrome
available, then run:

```sh
make docs-pages
```

This writes `docs/source_en/_build/pages/` with pre-rendered PNG diagrams.
For this repository, select **GitHub Actions** under **Settings > Pages**
and allow `main` to deploy to the `github-pages` environment.
