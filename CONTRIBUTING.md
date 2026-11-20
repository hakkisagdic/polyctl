# Contributing

The gate for this repository is stated here. [Tests](docs/commands.md#tests) describes the
same suite. `.github/workflows/tests.yml` runs the gate, and `.githooks/pre-push` runs
the local form below.

## Install

From a checkout, install this package with the `dev` extra declared in `pyproject.toml`:

```bash
python -m pip install -e ".[dev]"
```

That extra is `pytest` and `pytest-xdist` (`pytest>=8`, `pytest-xdist>=3.5`). Python 3.9
is the support floor (`requires-python` in `pyproject.toml`).

## Gate

One invocation:

```bash
python -m pip install -e ".[dev]" && python -m pytest -q -rs
```

`.github/workflows/tests.yml` runs the same two commands as separate steps:
`python -m pip install -e ".[dev]"`, then `python -m pytest -q -rs`. `-rs` lists each
skipped test and the reason it was skipped.

## Pre-push

`.githooks/pre-push` runs the suite on the machine that is pushing, before the push
leaves. The hook chooses the interpreter (a project virtualenv when that interpreter
is executable, otherwise `python3`, otherwise `python`) and runs it as `-m pytest -q -x`:
first the test files the pushed commits touch (`.githooks/changed_tests.py`), then the
whole suite. It sets `PYTHONDONTWRITEBYTECODE=1` on that process. It passes no `-rs`.

Where `import xdist` succeeds (the `dev` extra installs pytest-xdist), the hook adds
worker arguments. The count is `POLYCTL_PREPUSH_WORKERS`. The hook's lines are:

```sh
workers=${POLYCTL_PREPUSH_WORKERS:-4}
parallel=""
if [ "$workers" -gt 0 ] 2>/dev/null && "$PY" -c "import xdist" >/dev/null 2>&1; then
  parallel="-n $workers --dist loadfile"
fi
```

Unset, `POLYCTL_PREPUSH_WORKERS` is 4, so the arguments are `-n 4 --dist loadfile`.
`0` keeps a single process and adds no `-n`. Any other positive integer replaces the
`4` and stays with `--dist loadfile`. Without a successful `import xdist` the hook
stays on one process. Each process takes a home and a `PATH` of its own from
`tests/conftest.py`.

## Lint and type checking

This repository defines no lint and no type checking. `pyproject.toml` declares
neither, `.github/workflows/tests.yml` runs neither, and `.githooks/pre-push` runs
neither. No command for either is stated here.
