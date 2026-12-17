# Installation

Recurva needs **Python 3.12 or newer**. The runtime itself has exactly one
dependency (`rfc8785`, for canonical JSON); everything else is optional.

## From a clone

Start from a checkout of the revision you want to run. Verify that it
contains `scripts/bootstrap.sh` and `pyproject.toml` before continuing.
CI runs the bootstrap and Make commands on Ubuntu 24.04. Run them from
the checkout root with Bash, Make and a working `python3` on your PATH.
The bootstrap uses `python3 -m venv` and needs pip in that virtual
environment before it can install the pinned tools.

```bash
bash scripts/bootstrap.sh
```

It installs a pinned `uv`, a managed Python 3.12, and the project with its
locked dependencies from `uv.lock`. Then check that the install works:

```bash
make check     # ruff format + lint, mypy, pytest
```

Some Harvey integration tests require external checkouts and skip when those are unavailable.

If you already have Python 3.12+ and `uv`, you can use this command
instead, including on Windows.

```bash
uv sync --locked --extra tensorboard
```

For the remaining `python` commands, activate the environment with
`source .venv/bin/activate` in Bash or `.\.venv\Scripts\Activate.ps1` in
PowerShell. On Windows use `python -m pytest -q` for the test suite.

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
python -m recipes.single_layer_search.recipe --out runs/r1
python -m recurva.report --help
```

## What you need for the examples

The [recipes](../recipes/index.md) are deliberately self-contained: deterministic
toy tasks, no model calls, no containers, a few seconds each. Start there.

The [examples](../examples/harness2.md) are real experiments and need more —
a container runtime, benchmark data, and an OpenAI-compatible endpoint configured through a
`.env` file. Each example's README lists its own requirements.

```{note}
`.env` is git-ignored and holds credentials such as `LLM_BASE_URL` and
`LLM_API_KEY`. Never commit it. See [Models and providers](../guides/models.md)
for how the runtime reads it.
```
