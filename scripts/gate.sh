#!/bin/sh
# scripts/gate.sh [PYTEST ARGS...]: run the test suite from this checkout's own virtualenv.
#
# A gate that points at another checkout's .venv fails in a sandbox that may read only this
# checkout ("Operation not permitted: .../.venv/pyvenv.cfg"), and where it can read it, it tests
# the code that venv's editable install points at, not this checkout's. This script keeps .venv
# inside the checkout it lives in (uv when it is on PATH, python3 -m venv otherwise), installs
# this checkout editable with the `dev` extra whenever pyproject.toml changes, and runs pytest.
# POLYCTL_GATE_PYTHON picks the interpreter the venv is made from.
#
#   scripts/gate.sh                          # the whole suite
#   scripts/gate.sh -n 4 tests/test_gain.py  # arguments go to pytest
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"
venv="$root/.venv"
base="${POLYCTL_GATE_PYTHON:-python3}"
stamp="$venv/.gate-installed"
want="$root $(cksum < pyproject.toml)"

if [ ! -x "$venv/bin/python" ] || [ ! -f "$stamp" ] || [ "$(cat "$stamp")" != "$want" ]; then
  echo "gate: installing this checkout into $venv" >&2
  if command -v uv >/dev/null 2>&1; then
    uv venv -q --allow-existing --python "$base" "$venv"
    uv pip install -q --python "$venv/bin/python" -e ".[dev]"
  else
    [ -x "$venv/bin/python" ] || "$base" -m venv "$venv"
    "$venv/bin/python" -m pip install -q --disable-pip-version-check -e ".[dev]"
  fi
  printf '%s' "$want" > "$stamp"
fi

exec "$venv/bin/python" -m pytest -q -p no:cacheprovider "$@"
