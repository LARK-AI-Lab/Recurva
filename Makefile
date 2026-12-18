PYTHON := .venv/bin/python
SOURCES := recurva tests examples recipes
DOCS_SRC := docs/source_en
DOCS_OUT := $(DOCS_SRC)/_build/html

.PHONY: setup format lint typecheck test check docs docs-deps docs-pages docs-clean
setup:
	bash scripts/bootstrap.sh
format:
	$(PYTHON) -m ruff format --check $(SOURCES)
lint:
	$(PYTHON) -m ruff check $(SOURCES)
typecheck:
	$(PYTHON) -m mypy recurva
test:
	$(PYTHON) -m pytest -q
check: format lint typecheck test

docs-deps:
	$(PYTHON) -m pip install -q -r requirements/docs.txt
# -W turns any warning into an error, so a broken link or a page missing from
# the toctree fails the build instead of shipping a silent gap.
docs:
	LC_ALL=C PYTHONUTF8=1 $(PYTHON) -m sphinx -b html -t website -W --keep-going $(SPHINXOPTS) $(DOCS_SRC) $(DOCS_OUT)
	$(PYTHON) docs/check_links.py $(DOCS_OUT)
	@echo "open $(DOCS_OUT)/index.html"

# Render diagrams at build time and keep Sphinx caches outside the published tree.
docs-pages: DOCS_OUT := $(DOCS_SRC)/_build/pages
docs-pages: SPHINXOPTS := -E -d $(DOCS_SRC)/_build/pages-cache \
	-D html_show_sourcelink=0 -D html_copy_source=0 \
	-D mermaid_output_format=png -D mermaid_params=--scale,2,--backgroundColor,transparent
docs-pages: docs
	cp LICENSE $(DOCS_OUT)/LICENSE.txt

docs-clean:
	rm -rf $(DOCS_SRC)/_build
