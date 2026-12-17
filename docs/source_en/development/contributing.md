# Contributing

## The gate

```bash
make check      # ruff format --check, ruff check, mypy, pytest
```

The offline tests use simulated models and tasks. Some integrations skip
when external resources are absent. Run `make docs` for documentation
changes. CI builds the site with warnings treated as errors.

| Target | What it runs |
|---|---|
| `make format` | `ruff format --check` on `recurva tests examples recipes` |
| `make lint` | `ruff check` on the same |
| `make typecheck` | `mypy` on `recurva`, strict |
| `make test` | `pytest -q` |
| `make docs` | builds this site with `-W`, so a broken link fails the build |
| `make docs-deps` | installs `requirements/docs.txt` |

## Conventions

- Commit `uv.lock` and keep the pinned development and documentation
  environments reproducible.
- **Line length 100**, enforced by ruff. Prompt text is exempted per file in
  `pyproject.toml`, because wrapping it would change the prompt.
- **Type annotations throughout `recurva`** — mypy runs strict there.

## Where things live

```text
recurva/           the runtime; the only thing that ships as a package
recipes/           benchmark-independent algorithm patterns
examples/          real experiments bound to a benchmark
skills/            the development procedure, for a coding agent
docs/source_en/    this site
tests/             core runtime tests
recipes/tests/     tests of the four algorithm patterns
examples/*/tests/  benchmark-specific tests
```

## Writing documentation

The site is Markdown via MyST, built by Sphinx with the ReadTheDocs theme.

```bash
make docs-deps
make docs
python -m http.server --bind 127.0.0.1 --directory docs/source_en/_build/html
```

The build uses `-W`, so any broken cross-reference or page missing from the
toctree is an error rather than a silent gap. Add new pages to the `toctree` in
`docs/source_en/index.rst`.

```{important}
Run every snippet you put in the docs before shipping it, and paste **real**
output. Check every API signature against the installed package rather than
writing it from memory. Several errors have reached these pages that way and
each one was caught by actually running the code.
```

The layout reserves `docs/source_zh/` for a Chinese translation; nothing has
been written there yet.

## Reporting a result

Use the [event log](../guides/observability.md) to generate tables and
figures. Keep the script and configuration needed to reproduce them.
