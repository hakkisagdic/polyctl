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
A push that only deletes refs runs no tests.

Before any of that, the hook runs the program `git config hooks.privateScan` names, if the
key is set, with the arguments and the standard input git gave the hook. `core.hooksPath`
points at this repository's hooks, so a pre-push check your machine runs for every
repository does not run here by itself; that key is how to keep it. The key is the path of one
program and nothing else: arguments of your own go into a script it names. The push stops when the
program exits other than 0, and when the key names no file that can be executed. Without
the key nothing changes.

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

`POLYCTL_PREPUSH_SCOPE` is `full` unless set, and `full` is what is described above. With
`affected` the hook runs a selection and not the whole suite after it:

- the test files the pushed commits touch, as above;
- the test files that import a changed module, directly or through other modules, an import
  inside a function and a part that `lib.py` or `cli.py` loads included;
- for any change to a module under `src/polyctl`, every test file that starts polyctl as a
  process or reads its source;
- for a changed document, the documentation tests and the test files that name it;
- every critical test file: one with a line `# gate: kritik` in its first 4000 characters. The
  line is for a test of secrets and the scans for them, of state that must not be lost, of what
  the command line promises, or of the command starting at all.

It runs the whole suite instead, and prints each reason, when:

- a `conftest.py`, `tests/__init__.py`, `pyproject.toml`, `uv.lock`, `scripts/gate.sh` or
  anything under `.githooks/` changed;
- a changed file maps to no test: a module nothing in `tests/` reaches, a module deleted or
  renamed, a file under `src/polyctl` that is not Python, or any file that is neither the
  package, a test nor a document;
- more than 40% of the test files are selected (`AFFECTED_CAP` in `.githooks/changed_tests.py`);
- `POLYCTL_PREPUSH_ANDON` names a file that exists and does not say polyctl is green. The file is
  JSON: an object with a `state` of `green` or `red`, or one that holds such an object under
  `polyctl`. Unset, nothing is read; a path with no file there stops nothing and is named on standard error;
- git cannot compare what is pushed, the selection fails, or it is empty.

Most modules of the package import each other, so a change to one of them usually passes the
40%. What `affected` shortens is a push of tests or of documents.

`touched` is for a push to a branch other than main, whose pull request runs the whole suite before
main takes the change. It can miss a red, and the pull request then finds it, but only on Ubuntu: a red that
only macOS or Windows has shows where the whole suite runs there, so run it there now and then. The hook runs:

- the test files that changed, all of them, and the documentation tests for a changed document;
- every critical test file, as above;
- the test files that name a function or class the push changes, or a changed file of another kind. The names that
  fewest test files hold come first, while the selection stays within 45 files (`TOUCHED_CAP`): a name like `read` is in
  most of them.

It prints the names it left out and the changed files that no test it runs names. It runs the whole suite, and
prints why, when a push reaches main or a tag, when a file changed that every test runs on (`conftest.py`,
`pyproject.toml`, `uv.lock`, `scripts/gate.sh`, `.githooks/`), when git cannot compare what is pushed, and when the
selection fails. A critical test file that the push deletes is named. `POLYCTL_PREPUSH_ANDON` is not read for it.

Any other value of `POLYCTL_PREPUSH_SCOPE` is named and runs as `full`.

## Lint and type checking

This repository defines no lint and no type checking. `pyproject.toml` declares
neither, `.github/workflows/tests.yml` runs neither, and `.githooks/pre-push` runs
neither. No command for either is stated here.
