"""python3 -B .github/landing/test_reading.py - no network, a Git repository in a temporary folder."""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reading  # noqa: E402

REAL = reading.load_config()
CONFIG = dict(REAL, risky_paths={"payment": "pay", "landing": "^\\.github/"}, risky_content="password|token",
              harmless_paths=["^docs/"], unread_paths=["^src/"], test_paths=["^test/"], authors=["owner"], most_files=5)


def status(context, state, description="yazan=claude; kayit=FAB-1/123", login="owner"):
    return {"context": context, "state": state, "description": description, "creator": {"login": login}}


class Decision(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        self.git("init", "-q", "-b", "main")
        self.write("src/search.txt", "one\n\n\n\ntwo\n")
        self.git("switch", "-q", "-c", "work")

    def git(self, *args):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
                   GIT_COMMITTER_EMAIL="t@example.com", GIT_CONFIG_GLOBAL=os.devnull)
        return subprocess.run(["git", *args], cwd=self.root, env=env, check=True, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, encoding="utf-8").stdout.strip()

    def write(self, path, text):
        full = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)
        self.git("add", "-A")
        self.git("commit", "-qm", "x")
        return self.git("rev-parse", "HEAD")

    def state(self, statuses=(), labels=(), login="owner", tags=None, tag_only=False):
        head = self.git("rev-parse", "HEAD")
        pull = {"labels": [{"name": name} for name in labels], "user": {"login": login}, "head": {"sha": head}}
        known = statuses if isinstance(statuses, dict) else {head: statuses}
        return reading.decide(CONFIG, pull, "main", lambda sha: known.get(sha, []), self.root,
                              tags=lambda sha, _cwd: (tags or {}).get(sha, set()), tag_only=tag_only)[0]

    def test_a_harmless_change_needs_no_reader(self):
        self.write("src/search.txt", "one\n\n\n\nthree\n")
        self.write("docs/pay.md", "a password\n")
        self.assertEqual(self.state(), "success")

    def test_a_risky_path_or_content_waits(self):
        for path, text in (("src/Pay.txt", "x\n"), (".github/landing/config.json", "x\n"), ("src/a.bin", "\0token\n"),
                           ("src/search.txt", "one\nPassword = 1\n")):
            with self.subTest(path):
                self.git("reset", "-q", "--hard", "main")
                self.write(path, text)
                self.assertEqual(self.state(), "pending")

    def test_a_path_on_no_list_and_a_line_taken_from_a_test_wait(self):
        self.write("lib/unlisted.txt", "x\n")
        self.assertEqual(self.state(), "pending")
        self.git("switch", "-q", "main")
        self.git("branch", "-qD", "work")
        self.write("test/a.txt", "one\ntwo\n")
        self.git("switch", "-q", "-c", "work")
        self.write("test/a.txt", "one\ntwo\nthree\n")
        self.assertEqual(self.state(), "success")
        self.git("reset", "-q", "--hard", "main")
        self.write("test/a.txt", "one\nthree\n")
        self.assertEqual(self.state(), "pending")
        self.git("reset", "-q", "--hard", "main")
        self.git("rm", "-q", "test/a.txt")
        self.git("commit", "-qm", "x")
        self.assertEqual(self.state(), "pending")

    def test_a_line_that_looks_like_a_header_or_is_not_text(self):
        for line in ("++ password", "-- password", "x\x0cpassword", "x\0y"):
            with self.subTest(line):
                self.git("reset", "-q", "--hard", "main")
                self.write("src/search.txt", "one\n%s\n\n\ntwo\n" % line)
                self.assertEqual(self.state(), "pending")
        self.git("reset", "-q", "--hard", "main")
        with open(os.path.join(self.root, "src/other.txt"), "wb") as fh:
            fh.write("one \u015f\n".encode("iso-8859-9"))
        self.git("add", "-A")
        self.git("commit", "-qm", "x")
        self.assertEqual(self.state(), "pending")
        self.git("reset", "-q", "--hard", "main")
        self.write("src/picture.png", "\0\0")
        self.assertEqual(self.state(), "success")

    def test_a_moved_risky_file_waits(self):
        self.git("switch", "-q", "main")
        self.write("src/pay.txt", "a long line of text\n" * 9)
        self.git("switch", "-q", "work")
        self.git("merge", "-q", "main")
        self.git("mv", "src/pay.txt", "src/other.txt")
        self.git("commit", "-qm", "move")
        self.assertEqual(self.state(), "pending")

    def test_labels_size_and_an_outside_author(self):
        self.write("src/search.txt", "one\n\n\n\nthree\n")
        self.assertEqual(self.state(labels=[CONFIG["risk_label"]]), "pending")
        self.assertEqual(self.state(labels=[CONFIG["hold_label"]]), "failure")
        self.assertEqual(self.state(login="someone"), "pending")
        for number in range(6):
            self.write("src/%d.txt" % number, "x\n")
        self.assertEqual(self.state(), "pending")

    def test_what_counts_as_a_reading(self):
        self.write("src/pay.txt", "x\n")
        for expected, statuses in (
                ("success", [status("okuma/agy", "success")]),
                ("pending", [status("okuma/claude", "success")]),
                ("pending", [status("okuma/Claude", "success")]),
                ("pending", [status("okuma/agy", "success", "fine")]),
                ("pending", [status("okuma/agy", "success", "yazan=claude")]),
                ("pending", [status("okuma/agy", "success", login="someone")]),
                ("pending", [status("okuma/agy", "pending")]),
                ("pending", [status("inis-okuma", "success")]),
                ("failure", [status("okuma/agy", "error")]),
                ("failure", [status("okuma/agy", "failure", "")]),
                ("failure", [status("okuma/kiro", "success"), status("okuma/agy", "failure")]),
                ("failure", [status("okuma/agy", "success"), status("okuma/agy", "failure")])):
            with self.subTest(statuses):
                self.assertEqual(self.state(statuses), expected)

    def test_the_tag(self):
        head = self.write("src/pay.txt", "x\n")
        good = [status("okuma/agy", "success")]
        self.assertEqual(self.state(tags={head: {"gecti"}}, tag_only=True), "success")
        self.assertEqual(self.state(good, tag_only=True), "pending")
        self.assertEqual(self.state(good, tags={head: {"ret"}}), "failure")
        self.assertEqual(self.state(tags={head: {"gecti", "ret"}}, tag_only=True), "failure")
        self.assertEqual(self.state([status("okuma/agy", "failure")], tags={head: {"gecti"}}, tag_only=True), "failure")
        self.assertEqual(self.state(tags={"0" * 40: {"gecti"}}), "pending")

    def test_a_local_tag_proves_nothing(self):
        head = self.write("src/pay.txt", "x\n")
        self.git("clone", "-q", "--bare", ".", "remote.git")
        self.git("remote", "add", "origin", "remote.git")
        self.git("tag", "okuma/gecti/" + head)
        self.assertEqual(reading.read_tags(head, self.root), set())
        self.git("push", "-q", "origin", "okuma/gecti/" + head)
        self.assertEqual(reading.read_tags(head, self.root), {"gecti"})

    def test_a_new_commit_needs_a_new_reading(self):
        old = self.write("src/pay.txt", "x\n")
        self.write("src/pay.txt", "y\n")
        self.assertEqual(self.state({old: [status("okuma/agy", "success")]}), "pending")

    def advance_main(self):
        self.git("switch", "-q", "main")
        self.write("src/search.txt", "one\n\n\n\nthree\n")
        self.git("switch", "-q", "work")

    def test_a_clean_merge_of_main_carries_the_reading(self):
        old = self.write("src/pay.txt", "x\n")
        self.advance_main()
        self.git("merge", "-q", "--no-edit", "main")
        new = self.git("rev-parse", "HEAD")
        good, bad = [status("okuma/agy", "success")], [status("okuma/agy", "failure")]
        self.assertEqual(self.state({old: good}), "success")
        self.assertEqual(self.state({old: bad}), "failure")
        self.assertEqual(self.state({old: bad, new: good}), "failure")

    def test_a_long_chain_of_merges_keeps_a_failure_and_takes_a_new_reading(self):
        old = self.write("src/pay.txt", "x\n")
        for number in range(21):
            self.git("switch", "-q", "main")
            self.write("src/search.txt", "one\n\n\n\n%d\n" % number)
            self.git("switch", "-q", "work")
            self.git("merge", "-q", "--no-edit", "main")
        new = self.git("rev-parse", "HEAD")
        self.assertEqual(self.state({old: [status("okuma/agy", "failure")], new: [status("okuma/kiro", "success")]}), "failure")
        self.assertEqual(self.state({new: [status("okuma/kiro", "success")]}), "success")

    def test_a_failure_stays_when_the_risk_label_goes(self):
        self.write("src/search.txt", "one\n\n\n\nthree\n")
        self.assertEqual(self.state([status("okuma/agy", "failure")]), "failure")

    def test_the_default_branchs_own_history_is_not_walked(self):
        old = self.git("rev-parse", "main")
        self.git("switch", "-q", "-c", "side", "main")
        self.write("src/search.txt", "one\n\n\n\nside\n")
        self.git("switch", "-q", "main")
        self.git("merge", "-q", "--no-ff", "--no-edit", "side")
        self.assertEqual(self.state({old: [status("okuma/agy", "failure")]}), "pending")

    def test_an_app_cannot_pass_a_change_and_a_status_may_have_no_author(self):
        self.write("src/pay.txt", "x\n")
        config = dict(CONFIG, authors=["owner", "app[bot]"])
        with mock.patch.dict(globals(), CONFIG=config):
            self.assertEqual(self.state([status("okuma/agy", "success", login="app[bot]")]), "pending")
            self.assertEqual(self.state([status("okuma/agy", "failure", login="app[bot]")]), "failure")
        self.assertEqual(self.state([dict(status("okuma/agy", "success"), creator=None)]), "pending")

    def test_a_merge_changed_by_hand_does_not(self):
        old = self.write("src/pay.txt", "x\n")
        self.advance_main()
        self.git("merge", "-q", "--no-commit", "--no-ff", "main")
        self.write("src/pay.txt", "z\n")
        self.assertEqual(self.state({old: [status("okuma/agy", "success")]}), "pending")

    def test_a_merge_of_another_branch_does_not(self):
        old = self.write("src/pay.txt", "x\n")
        self.git("switch", "-q", "-c", "other", "main")
        self.write("src/pay2.txt", "x\n")
        self.git("switch", "-q", "work")
        self.git("merge", "-q", "--no-edit", "other")
        self.assertEqual(self.state({old: [status("okuma/agy", "success")]}), "pending")


class SameHead(unittest.TestCase):
    def run_main(self, others, labels=()):
        """main() for pull request 7 while others are open on the same commit: the states it writes."""
        def pull(number, names):
            return {"number": number, "state": "open", "draft": False, "node_id": "n", "labels": [{"name": name} for name in names],
                    "user": {"login": "owner"}, "base": {"ref": "main"}, "head": {"sha": "s1"}, "auto_merge": None}
        states, left = [], []

        def api(path, data=None, *_rest):
            if data is None:
                return pull(7, labels)
            states.append(data["state"])
            return None
        with tempfile.TemporaryDirectory() as folder:
            event = os.path.join(folder, "event.json")
            with open(event, "w", encoding="utf-8") as fh:
                fh.write('{"inputs": {"pr": "7"}}')
            environment = {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_EVENT_PATH": event, "GITHUB_SERVER_URL": "u", "GITHUB_RUN_ID": "1"}
            with mock.patch.dict(os.environ, environment), mock.patch.object(reading, "git"), \
                    mock.patch.object(reading, "risks", return_value=[]), mock.patch.object(reading, "reading", return_value=("none", "")), \
                    mock.patch.object(reading, "api", side_effect=api), \
                    mock.patch.object(reading, "pages", return_value=[pull(7, labels)] + [pull(n, names) for n, names in others.items()]):
                reading.main()
        return states, left

    def test_a_second_pull_request_cannot_lift_a_hold(self):
        self.assertEqual(self.run_main({8: []}), (["success"], []))
        self.assertEqual(self.run_main({8: ["inis-beklet"]}), (["failure"], []))
        self.assertEqual(self.run_main({8: []}, ["inis-beklet"]), (["failure"], []))


class Config(unittest.TestCase):
    def test_this_repository_names_its_sensitive_files(self):
        root = os.path.dirname(os.path.dirname(reading.HERE))
        for path in REAL["examples"]["risky"]:
            self.assertTrue(reading.path_risk(REAL, path), path)
            self.assertTrue(os.path.exists(os.path.join(root, path)), path + " is gone: name its successor")
        for path in REAL["examples"]["harmless"]:
            self.assertFalse(reading.path_risk(REAL, path), path)

    def test_the_landing_rules_guard_themselves(self):
        for path in (".github/landing/reading.py", ".github/landing/README.md", ".github/workflows/inis-okuma.yml",
                     ".gitattributes"):
            self.assertTrue(reading.path_risk(REAL, path), path)


if __name__ == "__main__":
    unittest.main()
