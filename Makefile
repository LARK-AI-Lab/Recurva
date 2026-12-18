PYTHON := .venv/bin/python
SOURCES := recurva tests examples recipes
DOCS_SRC := docs/source_en
DOCS_OUT := $(DOCS_SRC)/_build/html

.PHONY: setup format lint typecheck test check docs docs-deps docs-clean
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
	LC_ALL=C PYTHONUTF8=1 $(PYTHON) -m sphinx -b html -W --keep-going $(DOCS_SRC) $(DOCS_OUT)
	$(PYTHON) docs/check_links.py $(DOCS_OUT)
	@echo "open $(DOCS_OUT)/index.html"
docs-clean:
	rm -rf $(DOCS_SRC)/_build
