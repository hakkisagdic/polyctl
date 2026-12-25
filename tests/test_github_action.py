"""action.yml, the GitHub Action that has a pull request reviewed by another model family, runs only what polyctl has (GITHUB-ACTION).

A composite action is YAML, which nothing in the standard library reads, and a wrong word in it shows only on someone's
pull request. So it is read as text here: every polyctl command its steps run is one the parser accepts; no input reaches a
script but through the environment, since a pull request's title written into a script is a command its author
chose; the key is never an input; every input and output is documented; the release it installs is the one this
commit is; and `fail-on` decides what the review's exit does to the job.
"""
import os
import re
import shutil
import subprocess

import pytest

import polyctl
from polyctl import cli
from tests import standin
from tests.test_docs_commands import _commands, _refusals

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ACTION = os.path.join(ROOT, "action.yml")
DOC = os.path.join(ROOT, "docs", "github-action.md")


def _text(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _mapping(text, key):
    """{name: its lines} of one top-level mapping of the action, read by its indentation."""
    names, current, inside = {}, None, False
    for line in text.splitlines():
        if re.fullmatch(rf"{key}:\s*", line):
            inside = True
            continue
        if inside and re.match(r"\S", line):
            break
        named = re.fullmatch(r"  ([a-z][a-z0-9-]*):\s*", line) if inside else None
        if named:
            current = named.group(1)
            names[current] = []
        elif inside and current:
            names[current].append(line.strip())
    return names


def _scripts(text):
    """Each step's `run:` script, a line its backslash continues joined to the next."""
    scripts, lines = [], text.splitlines()
    for at, line in enumerate(lines):
        found = re.fullmatch(r"(\s*)run:\s*(.*)", line)
        if not found:
            continue
        indent, rest = len(found.group(1)), found.group(2).strip()
        if rest not in ("|", "|-", ">", ">-"):
            scripts.append(rest)
            continue
        body = []
        for follow in lines[at + 1:]:
            if follow.strip() and len(follow) - len(follow.lstrip()) <= indent:
                break
            body.append(follow.strip())
        scripts.append("\n".join(body).replace("\\\n", " "))
    return scripts


def test_every_polyctl_command_a_step_runs_is_one_the_parser_accepts():
    parser, ran = cli.build_parser(), []
    for script in _scripts(_text(ACTION)):
        for line in script.splitlines():
            for written, words in _commands(line, synopsis=False):
                ran.append(written)
                assert _refusals(parser, words[1:]) == [], written

    assert [written.split(" --")[0] for written in ran] == ["polyctl security-scan",
                                                            "polyctl config set review.api_providers \"ci "
                                                            "$REVIEW_BASE_URL $REVIEW_KEY_ENV\"", "polyctl ci review"]


def test_no_input_reaches_a_script_but_through_the_environment():
    scripts = _scripts(_text(ACTION))

    assert len(scripts) == 5 and not [script for script in scripts if "${{" in script]


def test_every_step_that_runs_a_script_names_its_shell():
    """A composite action's `run:` step without `shell:` is refused when the action loads, on someone's pull request."""
    steps = re.split(r"\n    - ", _text(ACTION).split("\n  steps:\n", 1)[1])
    runs = [step for step in steps if re.search(r"^\s*run:", step, re.M)]

    assert len(runs) == 5 and all(re.search(r"^\s+shell: bash$", step, re.M) for step in runs)


def test_the_key_is_named_by_an_input_and_never_given_as_one():
    inputs = _mapping(_text(ACTION), "inputs")

    assert "api-key-env" in inputs
    assert [name for name in inputs if re.search(r"(^|-)(key|token|secret|password)$", name)] == []


def test_every_input_and_output_is_documented_and_each_output_is_the_review_step_s():
    text, doc = _text(ACTION), _text(DOC)
    inputs, outputs = _mapping(text, "inputs"), _mapping(text, "outputs")

    assert sorted(inputs) == sorted(["model", "base-url", "api-key-env", "reviewer-family", "author-family", "base",
                                     "head", "boundary", "fail-on", "polyctl-version", "python-version", "sarif-path",
                                     "junit-path"])
    assert [name for name in list(inputs) + list(outputs) if f"`{name}`" not in doc] == []
    assert all(f"value: ${{{{ steps.review.outputs.{name} }}}}" in lines for name, lines in outputs.items())
    assert re.search(r"^\s+id: review$", text, re.M) and re.search(r"^  using: composite$", text, re.M)


def test_the_release_it_installs_is_the_one_this_commit_is():
    default = next(line for line in _mapping(_text(ACTION), "inputs")["polyctl-version"] if line.startswith("default:"))

    assert default == f'default: "{polyctl.__version__}"'


def _bash():
    """The bash a step's `shell: bash` runs in, or None. On Windows that is Git's, found beside the git that is on
    PATH: System32 holds a `bash.exe` too, which starts a Linux distribution and is no shell of a runner's."""
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")
    folder = os.path.dirname(os.path.realpath(git)) if git else ""
    for _ in range(3 if folder else 0):
        found = os.path.join(folder, "bin", "bash.exe")
        if os.path.isfile(found):
            return found
        folder = os.path.dirname(folder)
    return None


@pytest.mark.skipif(not _bash(), reason="the action's steps are bash scripts, and there is no bash here to run one")
@pytest.mark.parametrize("fail_on, exits", [
    ("needs-changes", {0: 0, 1: 1, 2: 2, 3: 3}),
    ("no-verdict", {0: 0, 1: 0, 2: 2, 3: 3}),
    ("never", {0: 0, 1: 0, 2: 0, 3: 0}),
    ("sometimes", {0: 2, 1: 2}),
])
def test_fail_on_decides_what_the_review_s_exit_does_to_the_job(tmp_path, fail_on, exits):
    review, = [script for script in _scripts(_text(ACTION)) if "polyctl ci review" in script]
    # The stand-in is a program named polyctl on Windows too, as the polyctl pip installs on a runner is (tests/standin.py).
    standin.program(tmp_path, "polyctl", "import os\nimport sys\nsys.exit(int(os.environ['STAND_IN_EXIT']))\n")
    for code, job in exits.items():
        env = dict(os.environ, PATH=f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}", STAND_IN_EXIT=str(code),
                   FAIL_ON=fail_on, GITHUB_STEP_SUMMARY=str(tmp_path / "summary"), GITHUB_OUTPUT=str(tmp_path / "out"))

        done = subprocess.run([_bash(), "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", review], env=env,
                              capture_output=True, text=True, encoding="utf-8")

        assert done.returncode == job, (fail_on, code, done.stderr)


def _step(name):
    """The lines of the action's step of that name."""
    steps = re.split(r"\n    - name: ", _text(ACTION).split("\n  steps:\n", 1)[1])
    step, = [step for step in steps if step.startswith(name + "\n")]
    return [line.strip() for line in step.splitlines()]


def test_the_scan_runs_only_when_a_report_is_asked_for_and_its_exit_waits_for_the_review():
    text = _text(ACTION)
    inputs = _mapping(text, "inputs")

    assert all('default: ""' in inputs[name] and "required: false" in inputs[name] for name in ("sarif-path", "junit-path"))
    assert "if: ${{ inputs.sarif-path != '' || inputs.junit-path != '' }}" in _step("Scan the checkout for secrets")
    assert ("if: ${{ steps.scan.outputs.exit != '' && steps.scan.outputs.exit != '0' }}"
            in _step("Fail on what the scan found"))
    names = re.findall(r"^    - name: (.*)$", text, re.M)
    assert names.index("Scan the checkout for secrets") < names.index("Review the change")
    assert names[-1] == "Fail on what the scan found"


@pytest.mark.skipif(not _bash(), reason="the action's steps are bash scripts, and there is no bash here to run one")
@pytest.mark.parametrize("leak, exits", [(True, 1), (False, 0)])
@pytest.mark.parametrize("asked", [("SARIF_PATH",), ("JUNIT_PATH",), ("SARIF_PATH", "JUNIT_PATH")])
def test_the_scan_step_leaves_its_files_and_hands_its_exit_to_the_last_step(tmp_path, leak, exits, asked):
    """polyctl itself runs here, as the step runs it, with paths a shell would split or expand were they in the script."""
    checkout, out = tmp_path / "checkout", tmp_path / "out"
    checkout.mkdir()
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    (checkout / "app.py").write_text("KEY = '%s'\n" % ("AKIA" + "B" * 16 if leak else ""), encoding="utf-8")
    standin.program(tmp_path / "bin", "polyctl",
                    f"import sys\nsys.path.insert(0, {os.path.join(ROOT, 'src')!r})\n"
                    "from polyctl import cli\nsys.exit(cli.main())\n")
    paths = {"SARIF_PATH": "a $(touch hit) b.sarif", "JUNIT_PATH": "a `touch hit` b.xml"}
    env = dict(os.environ, PATH=f"{tmp_path / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}", GITHUB_OUTPUT=str(out),
               **{name: path if name in asked else "" for name, path in paths.items()})
    scan, last = [next(script for script in _scripts(_text(ACTION)) if word in script)
                  for word in ("security-scan --paths", "SCAN_EXIT")]

    def run(script, **more):
        return subprocess.run([_bash(), "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script], cwd=str(checkout),
                              env=dict(env, **more), capture_output=True, text=True, encoding="utf-8")

    done = run(scan)

    assert done.returncode == 0, done.stderr
    assert out.read_text(encoding="utf-8") == f"exit={exits}\n"
    assert sorted(name for name in os.listdir(checkout) if name != ".polyctl") == sorted(
        [".git", "app.py"] + [paths[name] for name in asked])
    assert run(last, SCAN_EXIT="1").returncode == 1


def test_every_action_the_composite_uses_is_pinned_to_a_commit():
    """A tag can be moved to other code; a commit cannot (GITHUB-ACTION)."""
    import re
    with open(ACTION, encoding="utf-8") as fh:
        uses = re.findall(r"^\s*uses:\s*(\S+)", fh.read(), re.M)

    assert uses and all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", use) for use in uses), uses
