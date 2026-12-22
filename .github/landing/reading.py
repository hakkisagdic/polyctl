"""Decide whether a pull request may land, and write the answer as the commit status `inis-okuma`.

The copy on the default branch runs (pull_request_target, status, workflow_dispatch). A pull request's own code is
never run: only its diff is read. The order is: hold label, risk (label, author, size, paths, content), and for a
risky change the record that someone other than its writer read it. README.md beside this file has the rules.

A reading is recorded in one of two ways:
  a tag     refs/tags/okuma/gecti/<sha> (passed) or refs/tags/okuma/ret/<sha> (failed)
  a status  context okuma/<reader>, success or failure, description "yazan=<writer>; kayit=<where the report is>"
With the repository variable INIS_OKUMA=etiket only the tag can pass a change. A failure counts either way, and no
later pass on the same commit removes it: a new commit is needed.
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CONTEXT = "inis-okuma"
PICTURE = re.compile(r"\.(png|jpe?g|gif|webp|ico|icns|woff2?|ttf|pdf)$", re.I)
API = os.environ.get("GITHUB_API_URL", "https://api.github.com")
REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "")


def load_config():
    with open(os.path.join(HERE, "config.json"), encoding="utf-8") as fh:
        return json.load(fh)


def git(*args, cwd=None):
    done = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=cwd, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, encoding="utf-8", errors="replace")
    if done.returncode != 0:
        raise RuntimeError("git %s: %s" % (" ".join(args[:3]), done.stderr.strip()[-300:]))
    return done.stdout


def api(path, data=None):
    request = urllib.request.Request(
        "%s/repos/%s/%s" % (API, REPOSITORY, path), data=None if data is None else json.dumps(data).encode(),
        headers={"Authorization": "Bearer " + os.environ["GH_TOKEN"], "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=30) as answer:
                body = answer.read()
            return json.loads(body) if body else None
        except OSError as error:                  # an HTTPError is an OSError; a 4xx is never tried again
            if attempt == 3 or getattr(error, "code", 500) < 500:
                raise
            time.sleep(3 * (attempt + 1))


def pages(path):
    found, page = [], 1
    while True:
        part = api("%s%sper_page=100&page=%d" % (path, "&" if "?" in path else "?", page))
        found += part
        if len(part) < 100:
            return found
        page += 1


def harmless(config, path):
    return any(re.search(pattern, path) for pattern in config["harmless_paths"])


def is_test(config, path):
    return any(re.search(pattern, path) for pattern in config["test_paths"])


def path_risk(config, path):
    """Why a path needs a reader, or an empty string. A path that no list names needs one."""
    if harmless(config, path):
        return ""
    for kind, pattern in config["risky_paths"].items():
        if re.search(pattern, path.lower()):
            return kind
    if is_test(config, path) or any(re.search(pattern, path) for pattern in config["unread_paths"]):
        return ""
    return "not on the list of paths that land unread"


def changed_paths(base, head, cwd=None):
    """Every path base...head changes. A rename is two paths, so the old name is seen too."""
    return [path for path in git("diff", "--name-only", "--no-renames", "-z", base + "..." + head, cwd=cwd).split("\0")
            if path]


def changed_lines(diff):
    """The added and removed lines. A file header is told by its place: adding '++ x' gives a line '+++ x' that looks like one."""
    inside = False
    for line in diff.split("\n"):                 # splitlines also breaks at a form feed, and the rest would be lost
        if line.startswith("diff --git "):
            inside = False
        elif line.startswith("@@ "):
            inside = True
        elif inside and line[:1] in ("+", "-"):
            yield line[1:]


def losing_lines(base, head, paths, cwd=None):
    """The paths with removed lines, or that Git cannot count (binary)."""
    if not paths:
        return []
    counts = git("diff", "--numstat", "--no-renames", "-z", base + "..." + head, "--", *[":(literal)" + path for path in paths], cwd=cwd)
    return [row.split("\t", 2)[2] for row in counts.split("\0") if row and row.split("\t")[1] != "0"]


def risks(config, pull, base, head, cwd=None):
    """Why the change needs a reader; an empty list when it needs none."""
    found = []
    if config["risk_label"] in [label["name"] for label in pull["labels"]]:
        found.append("label " + config["risk_label"])
    if pull["user"]["login"] not in config["authors"]:
        found.append("outside author")
    paths = changed_paths(base, head, cwd)
    if not paths:
        found.append("empty diff")
    if len(paths) > config["most_files"]:
        found.append("%d files" % len(paths))
    for path in paths:
        kind = path_risk(config, path)
        if kind:
            return found + ["%s: %s" % (kind, path)]
    read = [path for path in paths if not harmless(config, path) and not PICTURE.search(path)]
    found += ["lines removed from a test: " + path for path in losing_lines(base, head, [p for p in read if is_test(config, p)], cwd)[:1]]
    if read and not found:
        # -a: a file Git calls binary is searched too, so a .gitattributes line hides nothing.
        diff = git("diff", "-a", "--no-renames", "--no-ext-diff", "--no-textconv", "-U0", base + "..." + head, "--",
                   *[":(literal)" + path for path in read], cwd=cwd)
        for line in changed_lines(diff):
            match = re.search(config["risky_content"], line.lower())
            if match or "\0" in line or "\ufffd" in line:
                return found + ["content: " + (match.group(0) if match else "not plain text")]
    return found


def before_clean_merge(head, base, cwd=None):
    """The commit before head when head only merges the default branch, with nothing resolved by hand; else ''."""
    parents = git("rev-list", "--parents", "-n1", head, cwd=cwd).split()[1:]
    if len(parents) != 2:
        return ""
    if not git("rev-list", "-n1", parents[0], "^" + base, cwd=cwd).strip():
        return ""       # nothing of the branch's own is left: the default branch's history is not walked
    try:
        git("merge-base", "--is-ancestor", parents[1], base, cwd=cwd)
        tree = git("merge-tree", "--write-tree", parents[0], parents[1], cwd=cwd).split()[0]
    except (RuntimeError, IndexError):
        return ""
    return parents[0] if tree == git("rev-parse", head + "^{tree}", cwd=cwd).strip() else ""


def parse_status(status):
    """(reader, writer, passed) or None. A pass that names no writer, or its own reader as writer, is no reading."""
    if not status["context"].startswith("okuma/") or status["state"] == "pending":
        return None
    reader, passed = status["context"][6:].lower(), status["state"] == "success"
    match = re.search(r"yazan=([\w.-]{2,40})\s*;\s*kayit=(\S+)", status.get("description") or "")
    if passed and (not re.fullmatch(r"[\w.-]{2,40}", reader) or not match or match.group(1).lower() == reader):
        return None
    return reader, match.group(1) if match else "?", passed


def read_tags(head, cwd=None):
    """The reading tags set on a commit, asked of the remote: a local tag proves nothing."""
    names = {"refs/tags/okuma/%s/%s" % (kind, head): kind for kind in ("gecti", "ret")}
    lines = [line.split("\t") for line in git("ls-remote", "origin", *names, cwd=cwd).splitlines()]
    return {names[line[1]] for line in lines if line[1] in names}


def reading(head, base, statuses, authors, cwd=None, tags=read_tags, tag_only=None):
    """('passed' | 'failed' | 'none', words). Merging the default branch in carries a pass over, and a failure too."""
    if tag_only is None:
        tag_only = os.environ.get("INIS_OKUMA") == "etiket"
    passed = None
    while head:
        found = tags(head, cwd)
        if "ret" in found:
            return "failed", "reading FAILED (tag, %s): a new commit is needed" % head[:8]
        if "gecti" in found and not passed:
            passed = "read: tag, " + head[:8]
        records = []
        for status in statuses(head):
            who, record = (status.get("creator") or {}).get("login") or "", parse_status(status)
            # An app opens pull requests too, so the pass it writes is not a reading. Its failure counts.
            if who in authors and record and not (record[2] and who.endswith("[bot]")):
                records.append(record)
        for reader, _writer, good in records:
            if not good:
                return "failed", "reading FAILED (%s, %s): a new commit is needed" % (reader, head[:8])
        if records and not passed and not tag_only:
            passed = "read: %s (writer %s), %s" % (records[0][0], records[0][1], head[:8])
        head = before_clean_merge(head, base, cwd)
    return ("passed", passed) if passed else ("none", "waits for a reader")


def decide(config, pull, base, statuses, cwd=None, **options):
    """(state, words) for the pull request's present head."""
    if config["hold_label"] in [label["name"] for label in pull["labels"]]:
        return "failure", "on hold: label " + config["hold_label"]
    head = pull["head"]["sha"]
    why = risks(config, pull, base, head, cwd)
    result, words = reading(head, base, statuses, config["authors"], cwd, **options)
    if result == "failed":      # also when nothing is risky: taking the risk label off must not erase a failed reading
        return "failure", words
    if not why:
        return "success", "not risky, no reader needed"
    return {"passed": "success", "none": "pending"}[result], words + " | " + why[0]


def read_pull(config, number):
    """The pull request as it is now. A status belongs to a commit: a second pull request opened from the same commit could otherwise turn
    the red status of a held one green. So the hold and risk labels of every open pull request with this head count for all of them."""
    pull = api("pulls/%d" % number)
    pull["same_head"] = [other for other in pages("pulls?state=open&base=" + config["default_branch"])
                         if other["head"]["sha"] == pull["head"]["sha"] and other["number"] != number]
    names = {label["name"] for label in pull["labels"]}
    for other in pull["same_head"]:
        pull["labels"] += [label for label in other["labels"]
                           if label["name"] in (config["hold_label"], config["risk_label"]) and label["name"] not in names]
    return pull


def main():
    config = load_config()
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as fh:
        event = json.load(fh)
    name = os.environ["GITHUB_EVENT_NAME"]
    if name == "status":
        # The reading may stand on an older commit that a clean merge carries over, so every open pull request with it is looked at.
        numbers = [pull["number"] for pull in pages("commits/%s/pulls" % event["sha"]) if pull["state"] == "open"]
    elif name == "workflow_dispatch":
        numbers = [int(event["inputs"]["pr"])]
    else:
        numbers = [event["pull_request"]["number"]]
    branch = config["default_branch"]
    base = "origin/" + branch
    git("fetch", "-q", "--no-tags", "origin", "+refs/heads/%s:refs/remotes/%s" % (branch, base))
    for number in numbers:
        pull = read_pull(config, number)
        if pull["state"] != "open" or pull["base"]["ref"] != branch:
            print("#%d does not land on %s" % (number, branch))
            continue
        head = pull["head"]["sha"]
        git("fetch", "-q", "--no-tags", "origin", "refs/pull/%d/head" % number)
        state, words = decide(config, pull, base, lambda sha: pages("commits/%s/statuses" % sha))
        if state == "success" and config["hold_label"] in [label["name"] for label in read_pull(config, number)["labels"]]:
            state, words = "failure", "on hold: label %s, set while this ran" % config["hold_label"]
        api("statuses/" + head, {
            "state": state, "context": CONTEXT, "description": words[:140],
            "target_url": "%s/%s/actions/runs/%s" % (os.environ["GITHUB_SERVER_URL"], REPOSITORY,
                                                     os.environ["GITHUB_RUN_ID"])})
        print("#%d: %s, %s" % (number, state, words))
    return 0


if __name__ == "__main__":
    sys.exit(main())
