# Installation

Recurva needs **Python 3.12 or newer**. The runtime itself has exactly one
dependency (`rfc8785`, for canonical JSON); everything else is optional.

## From a clone

The bootstrap script keeps every downloaded interpreter, package and cache
*inside the repository* — under `.tools/`, `.python/`, `.cache/` and `.venv/` —
so it cannot disturb a system Python or a conda environment:

```bash
git clone https://github.com/LARK-AI-Lab/Recurva.git
cd Recurva
bash scripts/bootstrap.sh
```

It installs a pinned `uv`, a managed Python 3.12, and the project with its
locked dependencies from `uv.lock`. Then check that the install works:

```bash
make check     # ruff format + lint, mypy, pytest
```

Some Harvey integration tests require external checkouts and skip when those are unavailable.

If you already have Python 3.12+ and `uv`, skip the bootstrap:

```bash
uv sync --locked --extra tensorboard
```

## Optional extras

| Extra | Install | What it adds |
|---|---|---|
| `tensorboard` | `uv sync --extra tensorboard` | `python -m recurva.tensorboard` — curves in TensorBoard |
| `docs` | `make docs-deps` | builds this documentation site |
| `harvey` | `uv sync --extra harvey` | runs the [Harvey LAB example](../examples/harvey.md) |

The core runtime, the [recipes](../recipes/index.md) and `python -m
recurva.report` all work without any extra.

## Running your code against it

The core package lives in `recurva/`. For a runtime-only installation,
run `python -m pip install .` from the repository root in your own virtual
environment. The bootstrap and `uv sync` install the local project in editable
mode. Run repository examples and recipes from the checkout root.

```bash
.venv/bin/python -m recipes.single_layer_search.recipe --out /tmp/r1
.venv/bin/python -m recurva.report --help
```

## What you need for the examples

The [recipes](../recipes/index.md) are deliberately self-contained: deterministic
toy tasks, no model calls, no containers, a few seconds each. Start there.

The [examples](../examples/harness2.md) are real experiments and need more —
docker, benchmark data, and an OpenAI-compatible endpoint configured through a
`.env` file. Each example's README lists its own requirements.

```{note}
`.env` is git-ignored and holds credentials such as `LLM_BASE_URL` and
`LLM_API_KEY`. Never commit it. See [Models and providers](../guides/models.md)
for how the runtime reads it.
```
