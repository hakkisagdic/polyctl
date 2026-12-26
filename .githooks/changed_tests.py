#!/usr/bin/env python3
"""The test files a push touches, which the pre-push hook runs before the whole suite, or in its place.

Git hands the hook one line per ref on standard input, `<local ref> <local sha> <remote ref> <remote
sha>`; this reads them and prints a test file per line. A changed test file is itself. A changed
source file brings each test file that names a function or class its diff touches. A change to the
suite's own conftest.py brings nothing, since every test may move with it, and so does a selection
past CAP files, which would take as long as the suite. What is printed only decides what runs first:
the whole suite runs after it whatever this prints, so a guess here can delay a red, never hide one.

With --affected (POLYCTL_PREPUSH_SCOPE=affected) nothing runs after it, so a guess would hide a red. It
prints either the test files that stand in for the suite or, for each reason they cannot, a line
`full: <reason>`: the hook runs the whole suite on any such line, on a failure here and on no answer. The
files are those above; each test that reaches a changed module through the imports of the package and of
the tests (conftest.py's own are followed only for a test that imports it: every test loads it); each that
runs or reads the package whole, for any change to it; and each holding a CRITICAL line.

With --touched (POLYCTL_PREPUSH_SCOPE=touched) nothing runs after it either, and a red it misses is the pull
request's to find: main takes nothing else. It is for a push to a branch other than main. The files are the changed
test files, each holding a CRITICAL line, and those that name what a changed file touches, the names fewest tests
hold first, up to TOUCHED_CAP files. Each `touched: ` line beyond the first says what no selected test speaks for.
"""
import ast
import collections
import json
import os
import re
import subprocess
import sys
import traceback
import warnings

CAP = 60
TOUCHED_CAP = 45        # --touched: some three minutes of the suite's eighteen on the machine that asked for it
AFFECTED_CAP = 40       # percent of the test files; a selection past it is the whole suite's work
DOCS = ("README.md", "README.tr.md", "CHANGELOG.md")
TOUCHED = re.compile(r"^[+-]\s*(?:async\s+)?(?:def|class)\s+(\w+)")
HEADER = re.compile(r"^@@.*@@\s*(?:async\s+)?(?:def|class)\s+(\w+)")
CRITICAL = re.compile(r"^# gate: kritik\b", re.MULTILINE)
# What every test runs on, or what chooses the tests: no selection can stand for a change to these.
EVERY_TEST = re.compile(r"(?:^|/)conftest\.py$|^\.githooks/"
                        r"|^(?:tests/__init__\.py|pyproject\.toml|uv\.lock|scripts/gate\.sh)$")
WHOLE = "*"             # the node of the import graph that stands for every module of the package
DOTTED = re.compile(r"\bpolyctl(?:\.\w+)+")
RUNS = re.compile(r"-m\s+polyctl\b")
# In a test's strings: a program for `python -c`, and the package's source or a launcher as a file.
RUNS_OR_READS = re.compile(r"\b(?:from|import)\s+polyctl\b|\bsrc[/\\]+polyctl\b|\bbin[/\\]+p(?:oly)?ctl\b")
COMMAND = re.compile(r"(?:\S*[/\\])?(?:polyctl|pctl|polyctl-watchdog|polyctl-api-review)(?:\.\w+)?(?=\s|$)")
STARTS = ("run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput", "system", "popen",
          "which")
BY_NAME = ("import_module", "__import__", "run_module")
BY_FILE = ("SourceFileLoader", "spec_from_file_location", "run_path")


def git(*args):
    result = subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return result.stdout if result.returncode == 0 else ""


def ranges(lines):
    """(base, tip) for each ref pushed; a deleted ref pushes nothing, and a new one is measured from main."""
    for line in lines:
        fields = line.split()
        if len(fields) != 4 or not fields[1].strip("0"):
            continue
        tip, remote = fields[1], fields[3]
        base = remote if remote.strip("0") else (git("merge-base", tip, "origin/HEAD").strip()
                                                 or git("merge-base", tip, "origin/main").strip())
        if base:
            yield base, tip


def names_touched(base, tip, path):
    """The functions and classes a source file's diff touches: the one each hunk is in, and each added or removed."""
    names = set()
    for line in git("diff", "-U0", f"{base}..{tip}", "--", path).splitlines():
        found = HEADER.match(line) or TOUCHED.match(line)
        if found and not found.group(1).startswith("__"):
            names.add(found.group(1))
    return names


def main():
    tests = sorted(name for name in os.listdir("tests") if name.startswith("test_") and name.endswith(".py"))
    chosen, names = set(), set()
    for base, tip in ranges(sys.stdin.read().splitlines()):
        for path in git("diff", "--name-only", "--diff-filter=d", f"{base}..{tip}").splitlines():
            if path == "tests/conftest.py":
                return 0
            if path.startswith("tests/") and os.path.basename(path) in tests:
                chosen.add(path)
            elif path.startswith("src/") and path.endswith(".py"):
                names |= names_touched(base, tip, path)
            elif path.startswith("docs/") or path in DOCS:
                chosen.update(f"tests/{name}" for name in tests if name.startswith("test_docs_"))
    if names:
        pattern = re.compile(r"\b(?:%s)\b" % "|".join(sorted(map(re.escape, names))))
        for name in tests:
            with open(os.path.join("tests", name), encoding="utf-8", errors="replace") as fh:
                if pattern.search(fh.read()):
                    chosen.add(f"tests/{name}")
    if len(chosen) <= CAP:
        print("\n".join(sorted(chosen)))
    return 0


def changes(base, tip):
    """(status, path) for each file that differs. A rename is a deletion and an addition; git failing raises."""
    fields = subprocess.run(["git", "diff", "--name-status", "--no-renames", "-z", f"{base}..{tip}", "--"], check=True,
                            capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.split("\0")
    return list(zip(fields[0::2], fields[1::2]))


def moved_tests(base, tip):
    """The old names of the test files that git sees renamed to another test file."""
    fields = subprocess.run(["git", "diff", "--name-status", "--find-renames", "--diff-filter=R", "-z", f"{base}..{tip}", "--", "tests"],
                            check=True, capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.split("\0")
    return {old for old, new in zip(fields[1::3], fields[2::3]) if re.fullmatch(r"tests/test_\w+\.py", new)}


def read(path):
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        return fh.read()


def modules():
    """Dotted name -> path, for every module of the package and of tests/ in this checkout."""
    found = {}
    for top, prefix in (("src/polyctl", "src/"), ("tests", "")):
        for folder, _, names in os.walk(top):
            for name in names:
                if name.endswith(".py"):
                    path = f"{folder}/{name}".replace(os.sep, "/")
                    dotted = path[len(prefix):-len(".py")].replace("/", ".")
                    found[dotted[:-len(".__init__")] if name == "__init__.py" else dotted] = path
    return found


def imports(name, known):
    """The modules `name` imports, at its top or inside a function, and WHOLE where that cannot be read."""
    path, edges = known[name], set()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")         # an odd escape in a test's string is not this script's news
        tree = ast.parse(read(path), path)

    def add(dotted):
        while dotted:                           # importing a.b.c runs a and a.b as well
            if dotted in known:
                edges.add(dotted)
            dotted = dotted.rpartition(".")[0]

    package = name if path.endswith("/__init__.py") else name.rpartition(".")[0]
    # lib.py's _part runs a part in the namespace of the module that loads it, one package up. Each call
    # names its part, so a call is the edge and the loader inside _part is none.
    packages = [package] + ([package.rpartition(".")[0]] if package.endswith(".parts") else [])
    loader = {id(node) for part in ast.walk(tree) if isinstance(part, ast.FunctionDef) and part.name == "_part"
              for node in ast.walk(part)}
    strings, commands, beside = set(), False, False
    for node in ast.walk(tree):
        # An argv or a shell line that begins with a command the package installs.
        if isinstance(node, ast.Call):
            called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
            head = node.args[:1] if called in STARTS else []
        else:
            head = node.elts[:1] if isinstance(node, (ast.List, ast.Tuple)) else []
        commands |= any(isinstance(word, ast.Constant) and COMMAND.match(str(word.value)) for word in head)
        if isinstance(node, ast.Import):
            for alias in node.names:
                # What `polyctl.<name>` then reads is not in the import.
                add(alias.name) if alias.name != "polyctl" else edges.update(("polyctl", WHOLE))
        elif isinstance(node, ast.ImportFrom):
            for within in packages if node.level else [""]:
                parts = within.split(".")
                base = ".".join(parts[:len(parts) - node.level + 1] if node.level else [])
                base = ".".join(filter(None, (base, node.module)))
                add(base)
                for alias in node.names:
                    add(f"{base}.{alias.name}")
        elif isinstance(node, ast.Call) and id(node) not in loader:
            first = node.args[0].value if node.args and isinstance(node.args[0], ast.Constant) else None
            literal = isinstance(first, str) and not first.startswith(".")
            if called == "_part" and literal:
                add(f"polyctl.parts.{first}")
            elif called in BY_NAME and literal:
                add(first)
            elif called == "_part" or called in BY_NAME or called in BY_FILE:
                edges.add(WHOLE)
        elif isinstance(node, ast.Attribute) and node.attr == "__file__":
            beside = True                       # `cli.__file__` leads to every file next to it
        elif isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            strings.add(node.value if isinstance(node.value, str) else node.value.decode("utf-8", "replace"))
    for text in strings:
        for dotted in DOTTED.findall(text):
            add(dotted)
    if any(map(RUNS.search, strings)) or "-m" in strings and any(re.fullmatch(r"polyctl(\.\w+)*", s) for s in strings):
        commands = True
    if commands:
        add("polyctl.__main__")
    # A test that starts the package or reads its source has no import to show for it. A module of the package that
    # starts it has the edge above and no more: what it starts is what __main__ imports.
    if path.startswith("tests/") and (commands or beside or any(map(RUNS_OR_READS.search, strings))
                                      or "polyctl" in strings and strings & {"src", "bin"}):
        edges.add(WHOLE)
    return edges


def andon():
    """Why the file POLYCTL_PREPUSH_ANDON names stops a selection, or None. Unset, nothing is read.

    It is a JSON object with a `state`, or one that holds such an object under `polyctl`. A file that is not there
    marks nothing, and is named on standard error, since a mistyped path marks nothing either (FAB-4847); one that is
    there and does not say green (or yesil) is taken as red.
    """
    path = os.environ.get("POLYCTL_PREPUSH_ANDON")
    if not path:
        return None
    try:
        data = json.loads(read(path))
    except FileNotFoundError:
        print(f"pre-push: POLYCTL_PREPUSH_ANDON names no file, so nothing is read from it: {path}", file=sys.stderr)
        return None
    except (OSError, ValueError) as error:
        return f"the file POLYCTL_PREPUSH_ANDON names cannot be read ({type(error).__name__})"
    row = data.get("polyctl", data) if isinstance(data, dict) else None
    state = str(row.get("state") if isinstance(row, dict) else None).lower()
    if state in ("green", "yesil"):
        return None
    if state in ("red", "kirmizi"):
        return "the file POLYCTL_PREPUSH_ANDON names marks polyctl red"
    return "the file POLYCTL_PREPUSH_ANDON names does not say polyctl is green"


def test_texts():
    folder = "tests"
    return {f"{folder}/{name}": read(os.path.join(folder, name)) for name in sorted(os.listdir(folder))
            if re.fullmatch(r"test_\w+\.py", name)}


def critical_among(texts):
    return {path for path, text in texts.items() if CRITICAL.search(text[:4000])}


def naming(texts, *words):
    """The test files that hold one of these words."""
    pattern = re.compile(r"(?<!\w)(?:%s)(?!\w)" % "|".join(sorted(map(re.escape, words))))
    return {path for path, text in texts.items() if pattern.search(text)}


def listed(items, most=6):
    return ", ".join(items[:most]) + (f" and {len(items) - most} more" if len(items) > most else "")


def touched(lines):
    """(test files, critical ones among them, every test file, what they leave out, reasons for the whole suite)."""
    texts = test_texts()
    critical = critical_among(texts)
    default = git("symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD").strip().partition("/")[2]
    chosen, reasons, left, gone = set(critical), [], [], []
    words = collections.defaultdict(set)        # what a test may name -> the changed files it speaks for
    pushed = set()
    lines = [line for line in lines if line.strip()]
    if not lines:
        reasons.append("git named no ref being pushed")
    for line in lines:
        fields = line.split()
        if len(fields) == 4 and not fields[1].strip("0"):
            continue                            # a deleted ref pushes nothing to test
        remote = fields[2] if len(fields) == 4 else line
        if not remote.startswith("refs/heads/") or remote[len("refs/heads/"):] in ("main", default):
            reasons.append(f"{remote} is pushed, and no pull request runs the suite before it")
        found = list(ranges([line]))
        if not found:
            reasons.append(f"nothing to compare {fields[0]} with")
        for base, tip in found:
            for status, path in changes(base, tip):
                pushed.add(path)
                if EVERY_TEST.search(path):
                    reasons.append(f"{path} changed, and every test may move with it")
                elif status != "D" and not os.path.isfile(path):
                    reasons.append(f"{path} is pushed and is no file in this checkout")
                elif path in texts:
                    chosen.add(path)
                    continue
                elif status == "D" and re.fullmatch(r"tests/test_\w+\.py", path) \
                        and CRITICAL.search(git("show", f"{base}:{path}")[:4000]) and path not in moved_tests(base, tip):
                    gone.append(path)
                if path.endswith(".md") or path.startswith("docs/"):
                    chosen.update(test for test in texts if test.startswith("tests/test_docs_"))
                names = names_touched(base, tip, path) if path.startswith("src/") and path.endswith(".py") else ()
                stem = [names_of(path)] if path.endswith((".py", ".json")) else []
                for word in names or [os.path.basename(path)] + stem:
                    words[word].add(path)
    tokens = {path: set(re.findall(r"\w+", text)) for path, text in texts.items()} if words else {}
    holding = {word: {path for path in texts if word in tokens[path]} if re.fullmatch(r"\w+", word)
               else naming(texts, word) for word in words}
    spoken, common = set(texts), []
    for word in sorted(words, key=lambda word: (len(holding[word]), word)):
        if holding[word] and len(chosen | holding[word]) <= TOUCHED_CAP:
            chosen |= holding[word]
            spoken |= words[word]
        elif holding[word]:
            common.append(f"{word} ({len(holding[word])})")
    if gone:
        left.append("a critical test file is deleted, and nothing runs in its place: " + listed(sorted(set(gone))))
    if common:
        left.append(f"past {TOUCHED_CAP} files, so not run for these names (test files that hold each): " + listed(common))
    silent = sorted(path for path in pushed - spoken if not re.fullmatch(r"tests/test_\w+\.py|docs/.*|.*\.md", path))
    if silent:
        left.append("no test that runs names what changed in " + listed(silent))
    if not chosen:
        reasons.append("no test file is selected")
    return sorted(chosen), critical, texts, left, list(dict.fromkeys(reasons))


def affected(lines):
    """(test files, critical ones among them, every test file, reasons the whole suite has to run instead)."""
    known = modules()
    texts = test_texts()
    importers = collections.defaultdict(set)
    for name in known:
        for imported in imports(name, known):
            importers[imported].add(name)
    names = {path: name for name, path in known.items()}

    def reach(*start):
        """The test files that import one of these modules, directly or through others; a test reaches itself."""
        seen, waiting = set(start), list(start)
        while waiting:
            new = importers[waiting.pop()] - seen
            seen |= new
            waiting.extend(new)
        return {known[name] for name in seen if known.get(name) in texts}

    critical = critical_among(texts)
    chosen, reasons = set(critical), [reason for reason in [andon()] if reason]
    lines = [line for line in lines if line.strip()]
    if not lines:
        reasons.append("git named no ref being pushed")
    for line in lines:
        fields = line.split()
        if len(fields) == 4 and not fields[1].strip("0"):
            continue                            # a deleted ref pushes nothing to test
        found = list(ranges([line]))
        if not found:
            reasons.append(f"nothing to compare {fields[0]} with")
        for base, tip in found:
            for status, path in changes(base, tip):
                document = path.endswith(".md") or path.startswith("docs/")
                if EVERY_TEST.search(path):
                    reasons.append(f"{path} changed, and every test may move with it")
                elif status != "D" and not os.path.isfile(path):
                    reasons.append(f"{path} is pushed and is no file in this checkout")
                elif path.startswith("src/polyctl/") and not path.endswith(".py"):
                    reasons.append(f"{path} is read at run time and maps to no test")
                elif path.startswith("src/polyctl/") and status == "D":
                    reasons.append(f"{path} was deleted or renamed, and no import leads from it any more")
                elif path.startswith("src/polyctl/"):
                    held = names_touched(base, tip, path)
                    mapped = reach(names[path]) | (naming(texts, *held) if held else set())
                    chosen |= mapped | reach(WHOLE)
                    if not mapped:
                        reasons.append(f"{path} maps to no test")
                elif path.startswith("tests/"):
                    # A test deleted leaves nothing of its own to run, but a test may still import it.
                    mapped = reach(names[path]) if path in names else naming(texts, os.path.basename(path), names_of(path))
                    chosen |= mapped
                    if not mapped and not (status == "D" and re.fullmatch(r"tests/test_\w+\.py", path)):
                        reasons.append(f"{path} maps to no test")
                elif document and not path.startswith("src/"):
                    chosen |= naming(texts, os.path.basename(path)) | {
                        test for test, text in texts.items() if test.startswith("tests/test_docs_")
                        or path.startswith("docs/") and "glob" in text and re.search(r"""["']docs["'/]""", text)}
                else:
                    reasons.append(f"{path} maps to no test")
    if len(chosen) * 100 > AFFECTED_CAP * len(texts):
        reasons.append(f"{len(chosen)} of {len(texts)} test files are selected, past {AFFECTED_CAP}%")
    if not chosen:
        reasons.append("no test file is selected")
    return sorted(chosen), critical, texts, list(dict.fromkeys(reasons))


def names_of(path):
    """tests/helper.py as an import would name it: helper."""
    return os.path.splitext(os.path.basename(path))[0]


def stand_in(scope):
    """Print the selection of `scope` that runs in place of the suite, or each reason it cannot."""
    try:
        lines, left = sys.stdin.read().splitlines(), []
        if scope == "touched":
            chosen, critical, texts, left, reasons = touched(lines)
        else:
            chosen, critical, texts, reasons = affected(lines)
    except Exception as error:                  # whatever it is, it is no answer, and the hook has to say so
        traceback.print_exc()
        reasons = [f"the selection failed ({type(error).__name__})"]
    if reasons:
        print("\n".join(f"full: {reason}" for reason in reasons))
    else:
        print(f"{scope}: {len(chosen)} of {len(texts)} test files, {len(critical)} of them critical")
        print("\n".join([f"{scope}: {line}" for line in left] + chosen))
    return 0


if __name__ == "__main__":
    sys.exit(stand_in(sys.argv[1][2:]) if sys.argv[1:] in (["--affected"], ["--touched"]) else main())
