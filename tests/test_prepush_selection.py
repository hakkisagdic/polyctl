"""The pre-push hook runs what a push touches before the whole suite (PREPUSH-PARALLEL).

`.githooks/changed_tests.py` reads the refs git hands the hook and prints the test files to run first.
It only orders the run - the whole suite runs after it - so these hold it to choosing well and to
choosing nothing where every test may move.
"""
import os
import subprocess
import sys
from pathlib import Path

HELPER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".githooks", "changed_tests.py")
HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".githooks", "pre-push")
ZERO = "0" * 40


def _git(cwd, *args):
    return subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=str(cwd), check=True,
                          capture_output=True, text=True).stdout.strip()


def _write(root, path, text):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _write(root, "src/polyctl/clock.py", "def parse_reset(text):\n    return text\n\n\ndef other(text):\n    return text\n")
    _write(root, "tests/test_clock.py", "from polyctl.clock import parse_reset\n")
    _write(root, "tests/test_other.py", "from polyctl.clock import other\n")
    _write(root, "tests/test_docs_names.py", "\n")
    _write(root, "tests/conftest.py", "\n")
    _write(root, "docs/guide.md", "# guide\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root, _git(root, "rev-parse", "HEAD")


def _pushed(root, base, change):
    """Commit `change` (path -> text) on top of base and ask the helper what to run first."""
    for path, text in change.items():
        _write(root, path, text)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "change")
    tip = _git(root, "rev-parse", "HEAD")
    refs = f"refs/heads/main {tip} refs/heads/main {base}\n"
    result = subprocess.run([sys.executable, HELPER], input=refs, cwd=str(root), capture_output=True, text=True,
                            check=True)
    return result.stdout.split()


def test_a_source_change_runs_first_the_tests_that_name_what_it_touched(tmp_path):
    root, base = _repo(tmp_path)

    chosen = _pushed(root, base, {"src/polyctl/clock.py": "def parse_reset(text):\n    return text.strip()\n\n\n"
                                                     "def other(text):\n    return text\n"})

    assert chosen == ["tests/test_clock.py"]


def test_a_changed_test_runs_itself_and_a_changed_document_runs_the_documentation_tests(tmp_path):
    root, base = _repo(tmp_path)

    chosen = _pushed(root, base, {"tests/test_other.py": "from polyctl.clock import other\n# more\n",
                                  "docs/guide.md": "# guide\n\nmore\n"})

    assert chosen == ["tests/test_docs_names.py", "tests/test_other.py"]


def test_a_change_to_the_suites_own_conftest_runs_nothing_first(tmp_path):
    root, base = _repo(tmp_path)

    assert _pushed(root, base, {"tests/conftest.py": "# every test may move with this\n",
                                "tests/test_other.py": "from polyctl.clock import other\n# more\n"}) == []


def test_a_deleted_ref_pushes_nothing_to_test(tmp_path):
    root, base = _repo(tmp_path)
    refs = f"(delete) {ZERO} refs/heads/gone {base}\n"

    result = subprocess.run([sys.executable, HELPER], input=refs, cwd=str(root), capture_output=True, text=True,
                            check=True)

    assert result.stdout.split() == []


def test_the_hook_says_pytest_is_missing_instead_of_tests_failed(tmp_path):
    """A worktree has no .venv, so the hook uses a python3 from PATH that may have no pytest.

    The suite did not fail - it never ran - so the hook must name pytest and the uv step, never "tests failed".
    """
    root, base = _repo(tmp_path)
    hook = root / ".githooks" / "pre-push"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(Path(HOOK).read_text(encoding="utf-8"), encoding="utf-8")
    hook.chmod(0o755)
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    # A python3 with no pytest: `-c "import pytest"` fails.
    fake_python = fake_bin / "python3"
    fake_python.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    fake_python.chmod(0o755)
    env = dict(os.environ, PATH=os.pathsep.join([str(fake_bin), os.environ.get("PATH", "")]))

    result = subprocess.run(["sh", ".githooks/pre-push"], check=False, cwd=str(root), input=f"refs/heads/main {base} "
                            f"refs/heads/main {base}\n", capture_output=True, text=True, env=env)

    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert "pytest" in output
    assert "uv sync" in output
    assert "tests failed" not in output


def test_the_hook_does_not_use_the_main_checkouts_venv_from_a_worktree(tmp_path):
    """A worktree has no .venv. Falling back to the main checkout's would test the main checkout's code.

    The main checkout has polyctl installed editable, so its Python imports src from the main root, not the worktree;
    subprocess tests would then exercise the wrong tree. The hook must use the PATH's python3 instead.
    """
    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q")
    _write(main, ".githooks/pre-push", Path(HOOK).read_text(encoding="utf-8"))
    _git(main, "add", "-A")
    _git(main, "commit", "-q", "-m", "base")
    marker = tmp_path / "main-venv-used"
    main_python = main / ".venv" / "bin" / "python"
    main_python.parent.mkdir(parents=True)
    main_python.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n", encoding="utf-8")
    main_python.chmod(0o755)
    worktree = tmp_path / "wt"
    _git(main, "worktree", "add", "-q", str(worktree), "-b", "slice", "HEAD")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    fake_python = fake_bin / "python3"
    fake_python.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    fake_python.chmod(0o755)
    env = dict(os.environ, PATH=os.pathsep.join([str(fake_bin), os.environ.get("PATH", "")]))

    result = subprocess.run(["sh", ".githooks/pre-push"], check=False, cwd=str(worktree), input="",
                            capture_output=True, text=True, env=env)

    assert not marker.exists(), "the hook used the main checkout's .venv from a worktree"
    assert result.returncode != 0
    assert "pytest" in result.stdout + result.stderr
