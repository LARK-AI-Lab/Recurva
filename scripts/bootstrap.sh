#!/usr/bin/env bash
# Every downloaded interpreter, package, and cache stays inside the repository.
set -euo pipefail
repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"
export UV_CACHE_DIR="$repo_root/.cache/uv"
export UV_PYTHON_INSTALL_DIR="$repo_root/.python"
export PIP_CACHE_DIR="$repo_root/.cache/pip"
python3 -m venv .tools/bootstrap
.tools/bootstrap/bin/python -m pip install --disable-pip-version-check -r requirements-bootstrap.txt
.tools/bootstrap/bin/uv sync --locked --extra tensorboard --python 3.12 --python-preference only-managed
.venv/bin/python --version
.venv/bin/python -m pip --version
