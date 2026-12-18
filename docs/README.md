# Recurva website

The homepage, blog and documentation share one Sphinx build. Edit the source
here, not the generated HTML on `gh-pages`.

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

## Static preview build

The public preview uses PNG diagrams instead of loading Mermaid in the browser.
With Mermaid CLI 11.12.0 (`mmdc`) and Chrome available, build into a fresh
output directory separate from the local preview:

```sh
.venv/bin/python -m sphinx -E -W --keep-going -b html \
  -d dist/doctrees -D html_show_sourcelink=0 -D html_copy_source=0 \
  -D mermaid_output_format=png -D mermaid_params=--scale,2,--backgroundColor,transparent \
  docs/source_en dist/site
.venv/bin/python docs/check_links.py dist/site
cp LICENSE dist/site/LICENSE.txt
touch dist/site/.nojekyll
```

Only the contents of `dist/site/` belong at the root of `gh-pages`. Keep
`.nojekyll` so Pages serves `_static/` and `_images/`. Building locally or
passing CI does not by itself update the public site.
