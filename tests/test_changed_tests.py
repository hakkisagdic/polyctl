"""POLYCTL_PREPUSH_SCOPE=affected or touched runs a selection in place of the suite, or says why not (FAB-4847).

`.githooks/changed_tests.py` only ordered the run while the whole suite followed it: a test it missed ran a
little later. With `affected` nothing follows, so a test it misses is a red nobody sees before main. A gate that
ran only the test named after a changed script once landed a break that way: another test started the script as a
process, and no import said so (FAB-3977). `touched` may miss one, because it runs only where a pull request runs the
suite before main takes the change. Each case here is a scratch repository with the real selector and hook.
"""
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parent.parent / ".githooks"
ZERO = "0" * 40
MARK = "# gate: " + "kritik\n"
FILES = {
    "pyproject.toml": "[project]\n",
    "docs/guide.md": "# guide\n",
    "scripts/gate.sh": "#!/bin/sh\n",
    "src/polyctl/__init__.py": "",
    "src/polyctl/__main__.py": "from .cli import main\n",
    "src/polyctl/cli.py": "from .lib import value\n\n\ndef main():\n    return value()\n",
    "src/polyctl/lib.py": "def value():\n    from . import deep\n    return deep.VALUE\n",
    "src/polyctl/deep.py": "VALUE = 1\n",
    "src/polyctl/alone.py": "VALUE = 1\n",
    "src/polyctl/orphan.py": "VALUE = 1\n",
    "src/polyctl/adapters/one.json": "{}\n",
    "tests/__init__.py": "",
    "tests/conftest.py": "",
    "tests/helper.py": "VALUE = 1\n",
    "tests/words.txt": "word\n",
    "tests/test_alone.py": "from polyctl import alone\n",
    "tests/test_cli.py": "from polyctl.cli import main\n",
    "tests/test_critical.py": '"""What must not break."""\n' + MARK,
    "tests/test_docs_guide.py": "",
    "tests/test_helped.py": "from tests.helper import VALUE\n",
    "tests/test_process.py": "import subprocess, sys\n\n\ndef test_it():\n"
                             "    subprocess.run([sys.executable, \"-m\", \"polyctl\", \"status\"])\n",
}
FILES.update({f"tests/test_other_{n}.py": "" for n in range(9)})


def _git(root, *args):
    return subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=str(root), check=True,
                          capture_output=True, text=True).stdout.strip()


def _commit(root, change):
    """Commit `change` (path -> text, or None to delete it) and return the line git hands the hook for it."""
    base = _git(root, "rev-parse", "HEAD")
    for path, text in change.items():
        target = root / path
        if text is None:
            target.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "change")
    return f"refs/heads/main {_git(root, 'rev-parse', 'HEAD')} refs/heads/main {base}\n"


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "commit", "-q", "--allow-empty", "-m", "empty")
    _commit(root, dict(FILES, **{f".githooks/{name}": (HOOKS / name).read_text(encoding="utf-8")
                                 for name in ("pre-push", "changed_tests.py")}))
    return root


def _select(root, refs, **env):
    """(the test files selected, the reasons for the whole suite); one of the two is empty."""
    lines = subprocess.run([sys.executable, str(HOOKS / "changed_tests.py"), "--affected"], input=refs, cwd=str(root),
                           capture_output=True, text=True, check=True, env=dict(os.environ, **env)).stdout.splitlines()
    reasons = [line[len("full: "):] for line in lines if line.startswith("full: ")]
    if reasons:
        assert len(reasons) == len(lines), "a selection was printed beside the reasons it does not hold"
        return [], reasons
    chosen = lines[1:]
    assert lines[0] == (f"affected: {len(chosen)} of {len(list((root / 'tests').glob('test_*.py')))} test files, "
                        "1 of them critical")
    return [os.path.basename(path)[len("test_"):-len(".py")] for path in chosen], []


def test_a_change_selects_the_tests_that_reach_it_through_other_modules(repo):
    """cli imports lib, lib imports deep inside a function, and the one test that imports cli names neither."""
    assert _select(repo, _commit(repo, {"src/polyctl/deep.py": "VALUE = 2\n"})) == (["cli", "critical", "process"], [])


def test_a_change_selects_a_test_that_only_starts_the_package_as_a_process(repo):
    """FAB-3977: nothing in test_process.py imports the package, and no import of cli leads to alone.py."""
    refs = _commit(repo, {"src/polyctl/alone.py": "VALUE = 2\n"})

    assert _select(repo, refs) == (["alone", "critical", "process"], [])


@pytest.mark.parametrize("starts", [
    'subprocess.run([sys.executable, "-m", "polyctl.cli"])\n',
    'subprocess.run(f"{sys.executable} -m polyctl status", shell=True)\n',
    'subprocess.run(["polyctl", "status"])\n',
    'subprocess.run("polyctl status", shell=True)\n',
    'ARGV = [str(ROOT / "bin" / "polyctl"), "status"]\n',
    'ARGV = [sys.executable, "-c", "from polyctl.cli import main; main()"]\n',
    'SOURCES = (ROOT / "src" / "polyctl").rglob("*.py")\n',
    'from polyctl import cli\nSOURCES = Path(cli.__file__).parent.rglob("*.py")\n',
    'from tests import conftest\n\n\ndef test_it():\n    subprocess.run(conftest.ARGV)\n',
])
def test_each_way_a_test_runs_or_reads_the_package_selects_it_for_any_module(repo, starts):
    _commit(repo, {"tests/conftest.py": 'import sys\nARGV = [sys.executable, "-m", "polyctl"]\n',
                   "tests/test_other_0.py": starts})

    assert _select(repo, _commit(repo, {"src/polyctl/alone.py": "VALUE = 2\n"}))[0] == [
        "alone", "critical", "other_0", "process"]


@pytest.mark.parametrize("reads", [
    "from .orphan import *\n",
    "def later():\n    import polyctl.orphan\n",
    "def later():\n    from .orphan import VALUE\n",
    "import importlib\nM = importlib.import_module('polyctl.orphan')\n",
    "import importlib\n\n\ndef load(name):\n    return importlib.import_module(name)\n",
    "def load(name):\n    return __import__('polyctl.' + name)\n",
])
def test_each_way_a_module_imports_another_is_an_edge(repo, reads):
    """A module that imports by a computed name may import any, so a change to any reaches whoever imports it."""
    _commit(repo, {"src/polyctl/alone.py": reads, "tests/test_other_0.py": "from polyctl import orphan\n"})

    assert _select(repo, _commit(repo, {"src/polyctl/orphan.py": "VALUE = 2\n"}))[0] == [
        "alone", "critical", "other_0", "process"]


def test_a_part_is_reached_through_the_module_that_loads_it_and_runs_as_that_module(repo):
    """The loader inside _part takes any name, and each call names one; a part's `from . import` is its host's."""
    _commit(repo, {
        "src/polyctl/alone.py": "from . import loader as A\nA._part('one', globals())\n",
        "src/polyctl/loader.py": "def _part(name, namespace):\n    from importlib.machinery import SourceFileLoader\n"
                                 "    exec(SourceFileLoader(name, name).get_code(name), namespace)\n",
        "src/polyctl/parts/__init__.py": "",
        "src/polyctl/parts/one.py": "def later():\n    from . import orphan\n",
        "tests/test_other_0.py": "from polyctl import loader\n"})

    for changed in ("src/polyctl/parts/one.py", "src/polyctl/orphan.py"):
        refs = _commit(repo, {changed: FILES.get(changed, "def later():\n    from . import orphan\n") + "# more\n"})
        assert _select(repo, refs) == (["alone", "critical", "process"], [])


@pytest.mark.parametrize("path,chosen", [
    ("docs/guide.md", ["critical", "docs_guide"]),
    ("tests/test_other_3.py", ["critical", "other_3"]),
    ("tests/helper.py", ["critical", "helped"]),
])
def test_a_critical_test_is_selected_beside_what_the_change_itself_selects(repo, path, chosen):
    assert _select(repo, _commit(repo, {path: FILES[path] + "# more\n"})) == (chosen, [])


def test_a_critical_line_counts_only_near_the_top_and_only_as_a_line(repo):
    _commit(repo, {"tests/test_other_1.py": "#" * 4000 + "\n" + MARK, "tests/test_other_2.py": "x = 1  " + MARK})

    assert _select(repo, _commit(repo, {"docs/guide.md": "more\n"}))[0] == ["critical", "docs_guide"]


def test_a_test_deleted_or_renamed_leaves_the_tests_that_named_it(repo):
    _commit(repo, {"tests/test_other_0.py": "from tests.test_other_1 import VALUE\n"})

    assert _select(repo, _commit(repo, {"tests/test_other_1.py": None, "tests/test_moved.py": ""}))[0] == [
        "critical", "moved", "other_0"]


EVERY = "{} changed, and every test may move with it"


@pytest.mark.parametrize("change,reason", [
    ({"tests/conftest.py": "# more\n"}, EVERY.format("tests/conftest.py")),
    ({"tests/__init__.py": "# more\n"}, EVERY.format("tests/__init__.py")),
    ({"pyproject.toml": "# more\n"}, EVERY.format("pyproject.toml")),
    ({"uv.lock": "# more\n"}, EVERY.format("uv.lock")),
    ({".githooks/pre-commit": "# more\n"}, EVERY.format(".githooks/pre-commit")),
    ({"scripts/gate.sh": "# more\n"}, EVERY.format("scripts/gate.sh")),
    ({"src/polyctl/orphan.py": "VALUE = 2\n"}, "src/polyctl/orphan.py maps to no test"),
    ({"src/other.py": "VALUE = 2\n"}, "src/other.py maps to no test"),
    ({"tests/words.txt": "more\n"}, "tests/words.txt maps to no test"),
    ({"action.yml": "more\n"}, "action.yml maps to no test"),
    ({"src/polyctl/adapters/one.json": "[]\n"},
     "src/polyctl/adapters/one.json is read at run time and maps to no test"),
    ({"src/polyctl/adapters/README.md": "more\n"},
     "src/polyctl/adapters/README.md is read at run time and maps to no test"),
    ({"src/polyctl/alone.py": None},
     "src/polyctl/alone.py was deleted or renamed, and no import leads from it any more"),
    ({"src/polyctl/alone.py": None, "src/polyctl/lone.py": "VALUE = 1\n",
      "tests/test_alone.py": "import polyctl.lone\n"},
     "src/polyctl/alone.py was deleted or renamed, and no import leads from it any more"),
    ({f"tests/test_other_{n}.py": "# more\n" for n in range(6)}, "7 of 15 test files are selected, past 40%"),
])
def test_a_change_no_selection_can_stand_for_gives_its_reason(repo, change, reason):
    assert _select(repo, _commit(repo, change)) == ([], [reason])


def test_every_reason_is_given_and_a_part_of_a_push_that_maps_hides_none(repo):
    refs = _commit(repo, {"pyproject.toml": "# more\n", "action.yml": "more\n", "tests/test_other_1.py": "# more\n"})

    assert _select(repo, refs)[1] == ["action.yml maps to no test", EVERY.format("pyproject.toml")]


def test_a_push_that_cannot_be_compared_is_the_whole_suite(repo):
    """A new branch with no main to measure from, a remote commit this clone lacks, no ref, another branch's file."""
    tip = _git(repo, "rev-parse", "HEAD")

    assert _select(repo, f"refs/heads/new {tip} refs/heads/new {ZERO}\n")[1] == [
        "nothing to compare refs/heads/new with"]
    assert _select(repo, f"refs/heads/main {tip} refs/heads/main {'a' * 40}\n")[1] == [
        "the selection failed (CalledProcessError)"]
    assert _select(repo, "\n")[1] == ["git named no ref being pushed"]
    refs = _commit(repo, {"src/polyctl/later.py": "VALUE = 1\n"})
    _git(repo, "checkout", "-q", tip)
    assert _select(repo, refs)[1] == ["src/polyctl/later.py is pushed and is no file in this checkout"]


def test_a_test_no_python_can_read_is_the_whole_suite(repo):
    refs = _commit(repo, {"tests/test_other_1.py": "def (\n"})

    assert _select(repo, refs)[1] == ["the selection failed (SyntaxError)"]


def test_nothing_selected_is_the_whole_suite(repo):
    refs = _commit(repo, {"tests/test_critical.py": None, "tests/test_docs_guide.py": None, "docs/guide.md": "more\n"})

    assert _select(repo, refs)[1] == ["no test file is selected"]


@pytest.mark.parametrize("text,reason", [
    (None, None),
    (json.dumps({"state": "green"}), None),
    (json.dumps({"polyctl": {"state": "yesil"}, "other": {"state": "kirmizi"}}), None),
    (json.dumps({"state": "red"}), "marks polyctl red"),
    (json.dumps({"polyctl": {"state": "kirmizi"}, "other": {"state": "yesil"}}), "marks polyctl red"),
    (json.dumps({"other": {"state": "yesil"}}), "does not say polyctl is green"),
    ("[]", "does not say polyctl is green"),
    ("not json", "cannot be read (JSONDecodeError)"),
])
def test_the_andon_file_is_read_only_where_the_variable_names_it(repo, tmp_path, text, reason):
    refs = _commit(repo, {"docs/guide.md": "more\n"})
    path = tmp_path / "andon.json"
    if text is not None:
        path.write_text(text, encoding="utf-8")

    assert _select(repo, refs)[1] == []
    assert _select(repo, refs, POLYCTL_PREPUSH_ANDON=str(path))[1] == (
        [f"the file POLYCTL_PREPUSH_ANDON names {reason}"] if reason else [])


def test_an_andon_path_with_no_file_is_named_on_standard_error(repo, tmp_path):
    """FAB-4847: a mistyped path read as a file that marks nothing, and nothing said so."""
    refs = _commit(repo, {"docs/guide.md": "more\n"})

    def said(path):
        return subprocess.run([sys.executable, str(HOOKS / "changed_tests.py"), "--affected"], input=refs, cwd=str(repo),
                              capture_output=True, text=True, check=True,
                              env=dict(os.environ, POLYCTL_PREPUSH_ANDON=str(path))).stderr

    (tmp_path / "andon.json").write_text(json.dumps({"state": "green"}), encoding="utf-8")
    assert said(tmp_path / "andon.json") == "" == said("")
    assert said(tmp_path / "andno.json") == (
        f"pre-push: POLYCTL_PREPUSH_ANDON names no file, so nothing is read from it: {tmp_path / 'andno.json'}\n")


# ---- the hook ----


def _push(root, refs, red=False, **env):
    """(exit status, what the hook printed, the files each pytest run was given) with pytest itself faked."""
    log = root.parent / "pytest.log"
    log.write_text("", encoding="utf-8")
    folder = root.parent / "bin"
    folder.mkdir(exist_ok=True)
    fake = folder / "python3"
    # Running the selector is real; `-c "import xdist"` fails, and `-m pytest -q -x FILE...` is only written down.
    fake.write_text(f"#!/bin/sh\ncase \"$*\" in\n  *xdist*) exit 1 ;;\n  -c*) exit 0 ;;\n"
                    f"  '-m pytest'*) echo \"$*\" >> {shlex.quote(str(log))}; exit {int(red)} ;;\nesac\n"
                    f"exec {shlex.quote(sys.executable)} \"$@\"\n", encoding="utf-8")
    fake.chmod(0o755)
    env = dict(os.environ, PATH=os.pathsep.join([str(folder), os.environ.get("PATH", "")]), **env)
    done = subprocess.run(["sh", ".githooks/pre-push"], cwd=str(root), input=refs, capture_output=True, text=True,
                          env=env, check=False)
    runs = [line[len("-m pytest -q -x"):].split() for line in log.read_text(encoding="utf-8").splitlines()]
    return done.returncode, done.stdout, runs


@pytest.mark.parametrize("env", [{}, {"POLYCTL_PREPUSH_SCOPE": ""}, {"POLYCTL_PREPUSH_SCOPE": "full"}])
def test_the_default_scope_runs_the_whole_suite_after_what_the_push_touches(repo, env):
    refs = _commit(repo, {"tests/test_other_1.py": "# more\n"})

    assert _push(repo, refs, POLYCTL_PREPUSH_ANDON="/no/such/file", **env) == (
        0, "pre-push: first the 1 test file(s) the pushed commits touch\n", [["tests/test_other_1.py"], []])


def test_affected_runs_the_selection_alone_and_prints_it(repo):
    refs = _commit(repo, {"tests/test_other_1.py": "# more\n"})

    assert _push(repo, refs, POLYCTL_PREPUSH_SCOPE="affected") == (
        0, "pre-push: affected: 2 of 15 test files, 1 of them critical\npre-push: tests/test_critical.py\n"
           "pre-push: tests/test_other_1.py\n", [["tests/test_critical.py", "tests/test_other_1.py"]])


def test_a_red_selection_refuses_the_push(repo):
    code, printed, runs = _push(repo, _commit(repo, {"tests/test_other_1.py": "# more\n"}), red=True,
                                POLYCTL_PREPUSH_SCOPE="affected")

    assert code == 1 and len(runs) == 1
    assert printed.endswith("pre-push: tests failed; push refused\n")


def test_a_reason_is_printed_and_the_whole_suite_runs(repo):
    code, printed, runs = _push(repo, _commit(repo, {"pyproject.toml": "# more\n", "action.yml": "more\n"}),
                                POLYCTL_PREPUSH_SCOPE="affected")

    assert (code, runs) == (0, [[]])
    assert printed == ("pre-push: the whole suite runs: action.yml maps to no test\n"
                       "pre-push: the whole suite runs: " + EVERY.format("pyproject.toml") + "\n")


@pytest.mark.parametrize("selector,reason", [
    ("import sys\nsys.exit(sys.argv[1:] == ['--affected'])\n", "the selector failed"),
    ("print('tests/test_other_1.py')\nraise SystemError\n", "the selector failed"),
    ("", "the selector named no test file"),
])
def test_a_selector_that_fails_or_says_nothing_never_means_nothing_to_run(repo, selector, reason):
    refs = _commit(repo, {".githooks/changed_tests.py": selector})

    code, printed, runs = _push(repo, refs, POLYCTL_PREPUSH_SCOPE="affected")

    assert code == 0 and runs[-1] == []
    assert printed.startswith(f"pre-push: the whole suite runs: {reason}\n")


@pytest.mark.parametrize("value", ["Affected", "none", "affected full", "Touched"])
def test_a_value_that_is_no_scope_is_named_and_runs_the_whole_suite(repo, value):
    code, printed, runs = _push(repo, _commit(repo, {"docs/guide.md": "more\n"}), POLYCTL_PREPUSH_SCOPE=value)

    assert code == 0 and runs[-1] == []
    assert printed.startswith("pre-push: the whole suite runs: POLYCTL_PREPUSH_SCOPE is not full, touched or affected: "
                              f"{value}\n")


@pytest.mark.parametrize("scope", ["full", "affected", "touched", "none"])
def test_a_push_that_only_deletes_refs_runs_nothing_in_any_scope(repo, scope):
    refs = f"(delete) {ZERO} refs/heads/gone {_git(repo, 'rev-parse', 'HEAD')}\n"

    assert _push(repo, refs, POLYCTL_PREPUSH_SCOPE=scope) == (0, "pre-push: only deletions, no tests to run\n", [])


def test_a_deletion_beside_an_update_is_no_reason(repo):
    refs = f"(delete) {ZERO} refs/heads/gone {'a' * 40}\n" + _commit(repo, {"docs/guide.md": "more\n"})

    assert _select(repo, refs) == (["critical", "docs_guide"], [])


# ---- touched: a branch whose pull request runs the suite ----


def _to(refs, remote="refs/heads/topic"):
    """The line of `_commit`, pushed to another ref."""
    local, tip, _, base = refs.split()
    return f"{local} {tip} {remote} {base}\n"


def _touched(root, refs, critical=1, **env):
    """(the test files selected, the lines on what they leave out, the reasons for the whole suite)."""
    lines = subprocess.run([sys.executable, str(HOOKS / "changed_tests.py"), "--touched"], input=refs, cwd=str(root),
                           capture_output=True, text=True, check=True, env=dict(os.environ, **env)).stdout.splitlines()
    reasons = [line[len("full: "):] for line in lines if line.startswith("full: ")]
    if reasons:
        assert len(reasons) == len(lines), "a selection was printed beside the reasons it does not hold"
        return [], [], reasons
    chosen = [line for line in lines if line.startswith("tests/")]
    assert lines[0].startswith(f"touched: {len(chosen)} of ") and lines[0].endswith(f" test files, {critical} of them critical")
    left = [line[len("touched: "):] for line in lines[1:] if not line.startswith("tests/")]
    assert len(lines) == 1 + len(left) + len(chosen)
    return [os.path.basename(path)[len("test_"):-len(".py")] for path in chosen], left, []


def test_touched_runs_the_tests_that_name_what_changed_and_not_all_that_reach_it(repo):
    """Changes `affected` answers with the whole suite in this repository: a data file, a workflow, src."""
    _commit(repo, {"tests/test_other_0.py": "value()\n", "tests/test_other_1.py": "NAME = 'one.json'\n",
                   "tests/test_other_2.py": "FLOW = 'workflows/tests.yml'\n"})
    lib = FILES["src/polyctl/lib.py"].replace("return deep.VALUE", "return deep.VALUE + 1")

    for path, text, chosen in [("src/polyctl/lib.py", lib, "other_0"), ("src/polyctl/adapters/one.json", "[]\n", "other_1"),
                               (".github/workflows/tests.yml", "on: push\n", "other_2"),
                               ("tests/test_other_3.py", "# more\n", "other_3"),
                               ("docs/guide.md", "more\n", "docs_guide")]:
        assert _touched(repo, _to(_commit(repo, {path: text}))) == (["critical", chosen], [], []), path


@pytest.mark.parametrize("change,named", [
    ({"src/polyctl/orphan.py": "VALUE = 2\n"}, "src/polyctl/orphan.py"),
    ({"src/polyctl/orphan.py": None}, "src/polyctl/orphan.py"),
    ({"action.yml": "# more\n", "setup.cfg": "# more\n"}, "action.yml, setup.cfg"),
])
def test_touched_says_which_change_no_test_that_runs_names(repo, change, named):
    assert _touched(repo, _to(_commit(repo, change))) == (
        ["critical"], [f"no test that runs names what changed in {named}"], [])


@pytest.mark.parametrize("path", ["tests/conftest.py", "pyproject.toml", "uv.lock", "scripts/gate.sh", ".githooks/pre-push"])
def test_touched_is_the_whole_suite_when_every_test_may_move(repo, path):
    refs = _commit(repo, {path: "# more\n"})

    assert _touched(repo, _to(refs))[2] == [f"{path} changed, and every test may move with it"]


def test_touched_says_that_a_critical_test_was_deleted(repo):
    _commit(repo, {"tests/test_second.py": "# gate: kritik\n", "tests/test_plain.py": "# nothing\n"})
    chosen, left, reasons = _touched(repo, _to(_commit(repo, {"tests/test_second.py": None, "tests/test_plain.py": None})))

    assert (chosen, reasons) == (["critical"], [])
    assert left == ["a critical test file is deleted, and nothing runs in its place: tests/test_second.py"]


def test_touched_does_not_call_a_renamed_critical_test_deleted(repo):
    text = "# gate: kritik\n" + "".join(f"# line {n}\n" for n in range(20))
    _commit(repo, {"tests/test_second.py": text})
    chosen, left, _ = _touched(repo, _to(_commit(repo, {"tests/test_second.py": None, "tests/test_renamed.py": text})), critical=2)

    assert "renamed" in chosen and not any("deleted" in line for line in left)


def test_touched_takes_the_rarest_names_first_and_says_which_it_left_out(repo):
    """A name like `read` is in most test files: taken with the others it would make the selection the suite."""
    _commit(repo, dict({f"tests/test_many_{n}.py": "often()\n" for n in range(60)},
                       **{"tests/test_other_0.py": "seldom()\n"}))
    refs = _to(_commit(repo, {"src/polyctl/alone.py": "def often():\n    pass\n\n\ndef seldom():\n    pass\n"}))

    assert _touched(repo, refs) == (["critical", "other_0"], [
        "past 45 files, so not run for these names (test files that hold each): often (60)"], [])


def test_a_changed_test_runs_however_many_changed(repo):
    many = {f"tests/test_many_{n}.py": "# more\n" for n in range(61)}

    assert len(_touched(repo, _to(_commit(repo, many)))[0]) == 62


@pytest.mark.parametrize("remote", ["refs/heads/main", "refs/heads/trunk", "refs/tags/v1"])
def test_touched_never_stands_in_for_the_suite_where_no_pull_request_runs_it(repo, remote):
    _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    refs = _commit(repo, {"tests/test_other_1.py": "# more\n"})
    reason = f"{remote} is pushed, and no pull request runs the suite before it"

    assert _touched(repo, _to(refs, remote)) == ([], [], [reason])
    assert _touched(repo, _to(refs) + _to(refs, remote)) == ([], [], [reason]), "beside a branch that may"
    code, printed, runs = _push(repo, _to(refs, remote), POLYCTL_PREPUSH_SCOPE="touched")
    assert (code, runs) == (0, [["tests/test_other_1.py"], []]), "as without the setting"
    assert printed.startswith(f"pre-push: the whole suite runs: {reason}\n")


def test_touched_that_cannot_be_compared_is_the_whole_suite(repo):
    tip = _git(repo, "rev-parse", "HEAD")

    assert _touched(repo, f"refs/heads/new {tip} refs/heads/new {ZERO}\n")[2] == [
        "nothing to compare refs/heads/new with"]
    assert _touched(repo, f"refs/heads/new {tip} refs/heads/new {'a' * 40}\n")[2] == [
        "the selection failed (CalledProcessError)"]
    assert _touched(repo, "\n")[2] == ["git named no ref being pushed"]
    refs = _to(_commit(repo, {"src/polyctl/later.py": "VALUE = 1\n"}))
    _git(repo, "checkout", "-q", tip)
    assert _touched(repo, refs)[2] == ["src/polyctl/later.py is pushed and is no file in this checkout"]


def test_the_hook_runs_what_touched_selects_alone_and_a_red_one_refuses_the_push(repo):
    refs = _to(_commit(repo, {"tests/test_other_1.py": "# more\n", "action.yml": "more\n"}))
    files = ["tests/test_critical.py", "tests/test_other_1.py"]

    code, printed, runs = _push(repo, refs, POLYCTL_PREPUSH_SCOPE="touched")
    assert (code, runs) == (0, [files])
    assert printed.splitlines() == ["pre-push: touched: 2 of 15 test files, 1 of them critical",
                                    "pre-push: touched: no test that runs names what changed in action.yml",
                                    *(f"pre-push: {path}" for path in files)]
    code, printed, runs = _push(repo, refs, red=True, POLYCTL_PREPUSH_SCOPE="touched")
    assert (code, runs) == (1, [files]) and printed.endswith("pre-push: tests failed; push refused\n")
