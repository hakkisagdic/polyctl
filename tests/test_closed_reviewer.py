"""A review that comes to a closed reviewer stops there, and calls neither it nor one after it (REVIEWER-CLOSED).

A route that cannot review hands over to the next one by itself, and only the word "fallback" said so: a reviewer a person
had decided to leave alone was asked all the same. Each reviewer here is a program that writes a line to a file of its
own whenever it is started, `--version` included, so "it was not called" is a count and not a reading of what polyctl printed.
"""
import json
import os
import re
import subprocess
import sys
import time
from datetime import date, datetime, timedelta

import pytest

from polyctl import allowlist as AL
from polyctl import cli, lib as A, matrix as M, storage
from polyctl import watchdog as W
from tests.conftest import SRC
from tests.standin import program
from tests.test_catchup_ready import _catchup, _configure, _land, _legacy_waiver
from tests.test_capability_matrix import _strict_config
from tests.test_review_chain import _repo_with_change
from tests.test_review_submit import _args, _submit
from tests.test_spec_check import GOOD

APPROVES = "print('VERDICT: APPROVED\\nBLOCKER: 0\\nHIGH: 0\\nMEDIUM: 0\\nLOW: 0')"
FAILS = "raise SystemExit(17)"                     # a plain failure: the walk goes on to the next route
WAITS = "raise SystemExit(75)"                     # a transient one: the walk comes back to it at its end
TOMORROW = (date.today() + timedelta(days=1)).isoformat()


@pytest.fixture
def reviewers(project, tmp_path):
    """make(name, does): a reviewer's route whose program counts its own starts; make.calls(name): how many."""
    calls = tmp_path / "calls"
    calls.mkdir()

    def make(name, does=APPROVES, **fields):
        path = program(tmp_path / "bin", name, "import sys\n"
                       f"open({str(calls / name)!r}, 'a').write('started\\n')\n"
                       "if '--version' in sys.argv: print('1.0'); raise SystemExit(0)\n" + does + "\n")
        return dict({"id": name, "family": f"family-{name}", "argv": [path, "{prompt}"]}, **fields)

    make.calls = lambda name: len((calls / name).read_text().splitlines()) if (calls / name).exists() else 0
    return make


def _chain(project, primary, *fallbacks):
    return dict(project, implementer=dict(project["implementer"], family="writer"), reviewer=dict(primary, fallbacks=list(fallbacks)))


def _polyctl(cfg, *words):
    args = cli.build_parser().parse_args(["reviewer", *words])
    return args.fn(cfg, args)


def _close(cfg, name, *more, why="its quota is kept for the release"):
    assert _polyctl(cfg, "close", name, "--why", why, *more) == 0


def _plain(capsys):
    captured = capsys.readouterr()
    return re.sub(r"\x1b\[[0-9;]*m", "", captured.out)


def _marks_file(root):
    return A.project_file(root, "closed-reviewers")


def _artefacts(root):
    folder = os.path.join(root, "semantic-review")
    return [open(os.path.join(folder, name), encoding="utf-8").read() for name in sorted(os.listdir(folder))]


# ---- K5: a mark, with a reason and an end, that touches nothing a person accepted ---------------------------------

def test_closing_a_reviewer_leaves_its_settings_as_accepted_and_asks_for_no_harness_seen(project, reviewers, capsys):
    root = project["root"]
    cfg = _configure(root, _chain(project, reviewers("one"), reviewers("two")))
    A.record_turn_baseline(root, "test")
    before = [change for change in A.unseen_harness_config(root)]
    config = open(os.path.join(root, ".polyctl", "config.json"), "rb").read()
    accepted = A.turn_digest("reviewer", A.turn_identity(cfg, "reviewer"))

    _close(cfg, "two", "--until", TOMORROW, "--by", "Ada")

    assert "closed two: closed through " + TOMORROW in _plain(capsys)
    assert open(os.path.join(root, ".polyctl", "config.json"), "rb").read() == config
    assert A.unseen_harness_config(root) == before
    assert A.turn_digest("reviewer", A.turn_identity(A.load_config(root), "reviewer")) == accepted
    assert not os.path.realpath(_marks_file(root)).startswith(os.path.realpath(root) + os.sep)
    mark = json.load(open(_marks_file(root), encoding="utf-8"))["closed"]["two"]
    assert (mark["why"], mark["until"], mark["by"]) == ("its quota is kept for the release", TOMORROW, "Ada")
    assert _polyctl(cfg) == 0
    shown = _plain(capsys).splitlines()
    assert re.search(r"one +open", shown[0]) and re.search(r"two +closed through", shown[1]) and "by Ada" in shown[2]


# ---- K6: the review stops at it ------------------------------------------------------------------------------------

def test_a_review_that_comes_to_a_closed_fallback_stops_and_calls_none_after_it(project, reviewers, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg = _chain(project, reviewers("one", FAILS), reviewers("two"), reviewers("three"))
    _close(cfg, "two", "--until", TOMORROW)
    capsys.readouterr()

    assert cli.cmd_review(cfg, _args()) == 3

    out = _plain(capsys)
    assert reviewers.calls("one") > 0 and reviewers.calls("two") == 0 and reviewers.calls("three") == 0
    assert "two is not called: closed through " + TOMORROW in out and "its quota is kept for the release" in out
    assert "before it, one gave no review: exited 17" in out and "three after it is not tried either" in out
    assert A.rounds(root, "semantic-review") == 0
    (body,) = _artefacts(root)
    assert "VERDICT: UNAVAILABLE" in body and "one: exited 17; two: closed through " + TOMORROW in body
    assert "three" not in body


def test_a_closed_primary_stops_the_review_before_anything_is_called(project, reviewers, capsys):
    _repo_with_change(project["root"])
    cfg = _chain(project, reviewers("one"), reviewers("two"))
    _close(cfg, "one")
    capsys.readouterr()

    assert cli.cmd_review(cfg, _args()) == 3

    assert reviewers.calls("one") == reviewers.calls("two") == 0
    assert "one is not called: closed until a person opens it: its quota is kept for the release" in _plain(capsys)


def test_a_route_that_would_be_retried_is_not_once_the_walk_stopped(project, reviewers, monkeypatch, capsys):
    """The walk ends where it comes to the closed reviewer: the second pass over transient failures does not start."""
    _repo_with_change(project["root"])
    waits = []
    monkeypatch.setattr(cli, "_review_retry_wait", waits.append)
    cfg = _chain(project, reviewers("one", WAITS), reviewers("two"))
    _close(cfg, "two")

    assert cli.cmd_review(cfg, _args()) == 3

    assert waits == [] and reviewers.calls("two") == 0


def test_a_reviewer_closed_before_the_second_pass_is_not_called_again(project, reviewers, monkeypatch):
    _repo_with_change(project["root"])
    cfg = _chain(project, reviewers("one", WAITS), reviewers("two", WAITS))
    seen = []

    def closes(seconds):
        seen.extend([reviewers.calls("one"), reviewers.calls("two")])
        _close(cfg, "one")

    monkeypatch.setattr(cli, "_review_retry_wait", closes)

    assert cli.cmd_review(cfg, _args()) == 3

    assert seen[0] > 0 and [reviewers.calls("one"), reviewers.calls("two")] == seen


def test_a_mark_written_while_the_reviewer_waits_for_quota_holds_it(project, reviewers, monkeypatch, capsys):
    """The wait for quota headroom can take minutes, and the mark is read again after it."""
    _repo_with_change(project["root"])
    cfg = _chain(project, reviewers("one"), reviewers("two"))
    rotated = []

    def rotate(*args, **kw):
        rotated.append(1)
        _close(cfg, "one")
        return {"ok": True}

    monkeypatch.setattr(A, "rotate_if_exhausted", rotate)

    assert cli.cmd_review(cfg, _args()) == 3
    assert rotated == [1] and reviewers.calls("one") == reviewers.calls("two") == 0

    # And once it stands, no quota is rotated for a reviewer that will not run.
    assert cli.cmd_review(cfg, _args()) == 3
    assert rotated == [1]


def test_each_section_of_a_review_reads_the_mark_again(project, reviewers, monkeypatch):
    root = project["root"]
    _repo_with_change(root)
    cfg = _chain(project, reviewers("one"))
    monkeypatch.setattr(cli, "review_sections", lambda *a: ([{"name": "first", "question": "a?"},
                                                             {"name": "second", "question": "b?"}], None))
    asked, chain = [], cli._invoke_reviewer_chain

    def between(*args, **kw):
        if asked:
            _close(cfg, "one")
        result = chain(*args, **kw)
        asked.append(reviewers.calls("one"))
        return result

    monkeypatch.setattr(cli, "_invoke_reviewer_chain", between)

    assert cli.cmd_review(cfg, _args()) == 3

    assert len(asked) == 2 and asked[0] == asked[1] > 0


def test_a_submitted_review_stops_too_and_its_collect_says_why(project, reviewers, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg = _chain(project, reviewers("one", FAILS), reviewers("two"))
    spawned = []
    assert _submit(cfg, monkeypatch, spawned) == 0
    _close(cfg, "two")                                      # after the submit, before its run comes to it

    assert cli.cmd_review(cfg, _args(run=spawned[0], boundary=None)) == 3

    assert reviewers.calls("two") == 0
    state = cli._review_state(root, spawned[0])
    assert state["state"] == "unavailable" and state["verdict"] == "UNAVAILABLE"
    capsys.readouterr()
    assert cli.cmd_review(cfg, _args(action="collect", rid=spawned[0])) == 0
    assert "stopped at a closed reviewer, two: closed until a person opens it" in _plain(capsys)


def test_the_second_family_an_enterprise_review_asks_is_held_by_its_mark(project, reviewers, capsys):
    one, two, three = reviewers("one"), reviewers("two"), reviewers("three")
    cfg = _chain(project, one, two, three)
    _close(cfg, "two")
    first = {"used": one, "used_position": 0}

    extra, out, problem = cli._second_work_review(cfg, [one, two, three], first, "prompt", b"diff", None, "prompt",
                                                  False, [])

    assert extra is None and out is None
    assert "two is not called: closed until a person opens it" in problem
    assert reviewers.calls("two") == reviewers.calls("three") == 0


def _typed_enterprise(root):
    board = os.path.join(root, ".polyctl", "board.md")
    text = open(board, encoding="utf-8").read()
    open(board, "w", encoding="utf-8").write(
        text.replace("## running\n", "## running\n- [S1] change · acceptance: it works · type: enterprise"
                     " · spec: .polyctl/S1-spec.md\n"))
    # An enterprise row is reviewed only with a complete spec (FAB-5266).
    open(os.path.join(root, ".polyctl", "S1-spec.md"), "w", encoding="utf-8").write(GOOD)


def test_a_submitted_enterprise_review_says_which_second_reviewer_was_closed(project, reviewers, monkeypatch, capsys):
    root = project["root"]
    _repo_with_change(root)
    _typed_enterprise(root)
    cfg = _chain(project, reviewers("one"), reviewers("two"))
    spawned = []
    assert _submit(cfg, monkeypatch, spawned) == 0
    _close(cfg, "two")

    assert cli.cmd_review(cfg, _args(run=spawned[0], boundary=None)) == 3

    assert reviewers.calls("one") > 0 and reviewers.calls("two") == 0
    capsys.readouterr()
    assert cli.cmd_review(cfg, _args(action="collect", rid=spawned[0])) == 0
    assert "enterprise not reviewed: the second reviewer family's two is not called: closed until" in _plain(capsys)


# ---- a statement of who wrote the candidate opens no closed reviewer (FAB-4945) -----------------------------------

def test_naming_the_closed_reviewers_family_as_an_author_does_not_carry_the_review_past_it(project, reviewers, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg = _chain(project, reviewers("one", FAILS), reviewers("two"), reviewers("three"))
    _close(cfg, "two")
    capsys.readouterr()

    assert cli.cmd_review(cfg, _args(authors=["google", "family-two"])) == 3

    out = _plain(capsys)
    assert reviewers.calls("one") > 0 and reviewers.calls("two") == reviewers.calls("three") == 0
    assert "reviewer two not run: it declares the author's model family (family-two)" in out
    assert "two is not called: closed until a person opens it" in out and "before it, one gave no review" in out
    assert "three after it is not tried either" in out
    (body,) = _artefacts(root)
    assert "VERDICT: UNAVAILABLE" in body and "one: exited 17; two: closed until a person opens it" in body


def test_a_closed_primary_of_the_authors_family_stops_the_review_and_an_answer_before_a_closed_one_stands(
        project, reviewers, capsys):
    _repo_with_change(project["root"])
    cfg = _chain(project, reviewers("one"), reviewers("two"))
    _close(cfg, "one")
    assert cli.cmd_review(cfg, _args(authors=["family-one"])) == 3
    assert reviewers.calls("one") == reviewers.calls("two") == 0
    # The same marks, and the walk is answered before it comes to the closed one.
    cfg = _chain(project, reviewers("two"), reviewers("one"))
    assert cli.cmd_review(cfg, _args(authors=["family-one"])) == 0
    assert reviewers.calls("one") == 0 and reviewers.calls("two") > 0


def test_a_closed_reviewer_left_out_at_the_end_of_the_chain_ends_the_walk_with_no_second_pass(
        project, reviewers, monkeypatch, capsys):
    _repo_with_change(project["root"])
    waits = []
    monkeypatch.setattr(cli, "_review_retry_wait", waits.append)
    cfg = _chain(project, reviewers("one", WAITS), reviewers("two"))
    _close(cfg, "two")
    assert cli.cmd_review(cfg, _args(authors=["family-two"])) == 3
    assert waits == [] and "it stops here; `polyctl reviewer`" in _plain(capsys)


def test_with_no_reviewer_left_the_refusal_says_that_one_is_closed_too(project, reviewers, capsys):
    _repo_with_change(project["root"])
    cfg = _chain(project, reviewers("one"))
    _close(cfg, "one")
    assert cli.cmd_review(cfg, _args(authors=["family-one"])) == 2
    assert "(family-one), and it is closed until a person opens it" in _plain(capsys)


def test_the_probe_and_the_second_family_stop_at_a_closed_reviewer_their_chain_leaves_out(project, reviewers, capsys):
    one, two, three = reviewers("one", FAILS), reviewers("two"), reviewers("three")
    kin = dict(project, implementer=dict(project["implementer"], family="family-two"))
    cfg = _chain(kin, one, two, three)
    _close(cfg, "two")
    probe = cli._reviewer_probe(cfg)
    assert (probe["kind"], probe["route"]) == ("closed", "two") and reviewers.calls("three") == 0

    first = {"used": one, "used_position": 0, "chain": [one, three]}
    extra, out, problem = cli._second_work_review(cfg, [one, three], first, "prompt", b"diff", None, "prompt", False, [],
                                                  left_out=cli._left_out([one, two, three], [one, three]))
    assert extra is None and "two is not called: closed" in problem and reviewers.calls("three") == 0


def test_a_strict_walk_stops_at_a_closed_binding_of_the_authors_family(project, tmp_path, capsys):
    counted = tmp_path / "fallback-calls"
    _repo_with_change(project["root"])
    cfg = _strict_config(project, fallback_script=f"open({str(counted)!r}, 'a').write('x')")
    _close(cfg, "binding.primary")
    capsys.readouterr()

    assert cli.cmd_review(cfg, _args(authors=["review-family"])) == 3

    assert not counted.exists() and "binding.primary is not called: closed" in _plain(capsys)
    (body,) = _artefacts(project["root"])
    assert [row["outcome"] for row in A.review_evidence(body)["reviewer_attempts"]] == ["ineligible", "not-attempted"]
    assert "binding.primary: reviewer closed" in body and "its quota is kept" not in body


def test_a_strict_projects_binding_is_closed_by_its_name(project, tmp_path, capsys):
    counted = tmp_path / "fallback-calls"
    root = project["root"]
    _repo_with_change(root)
    cfg = _strict_config(project, primary_script=FAILS, fallback_script=f"open({str(counted)!r}, 'a').write('x')")
    _close(cfg, "binding.fallback")
    capsys.readouterr()

    assert cli.cmd_review(cfg, _args()) == 3

    out = _plain(capsys)
    assert not counted.exists()
    assert "binding.fallback is not called: closed until a person opens it" in out
    assert "before it, binding.primary gave no review: exited 17" in out
    (body,) = _artefacts(root)
    attempts = A.review_evidence(body)["reviewer_attempts"]
    assert [row["reason"] for row in attempts] == ["runtime unavailable", "reviewer closed"]
    assert "its quota is kept" not in body                 # strict evidence holds no free text


def test_strict_evidence_says_a_route_after_the_closed_one_was_not_attempted(project):
    resolution = M.resolve(_strict_config(project))
    chain = resolution["reviewers"]
    attempts = cli._strict_attempt_snapshot(resolution, {
        "used_position": None, "chain": chain,
        "failures": {0: {"kind": "closed", "reason": "closed"}},
        "closed": {"name": "binding.primary", "reason": "closed"}})

    assert [(row["outcome"], row["reason"]) for row in attempts] == [("unavailable", "reviewer closed"),
                                                                     ("not-attempted", "")]


def test_a_tool_reviewer_is_held_as_any_other(project, reviewers, tmp_path, monkeypatch, capsys):
    """An API reviewer is a route of the same walk: its tool is not looked for, started, or asked its version by doctor."""
    _repo_with_change(project["root"])
    tool = "polyctl-api-review"
    reviewers(tool)
    monkeypatch.setenv("PATH", str(tmp_path / "bin") + os.pathsep + os.environ.get("PATH", ""))
    api = dict(A.compose_reviewer("openai-api", model="some-model", family="other"), id="api")
    cfg = _chain(project, api, reviewers("two"))
    assert cli._shipped_tool_lines(project["root"], cli._closed_programs(cfg)) and reviewers.calls(tool) == 1
    _close(cfg, "api")

    assert cli.cmd_review(cfg, _args()) == 3
    assert "api is not called" in _plain(capsys) and reviewers.calls("two") == 0
    cli.cmd_doctor(cfg, cli.build_parser().parse_args(["doctor"]))

    assert reviewers.calls(tool) == 1


def test_catch_up_leaves_its_waiver_open_at_a_closed_reviewer(project, reviewers, monkeypatch, capsys):
    """The scheduled catch-up the watchdog starts is this same command."""
    root = project["root"]
    cfg = dict(_configure(root, _chain(project, reviewers("one"), reviewers("two"))), root=root)
    _land(root, "a.py", "value = 0\n", "base")
    _legacy_waiver(root, "B1")
    _land(root, "a.py", "value = 1\n", "b1")
    monkeypatch.setattr(W, "run", lambda ns: 0)
    _close(cfg, "one")

    assert _catchup(cfg, author_family="writer-family", by="Ada") != 0

    assert "reviewer still unavailable" in _plain(capsys)
    assert reviewers.calls("one") == reviewers.calls("two") == 0
    assert [waiver["slice"] for waiver in A.open_waivers(root)] == ["B1"]


def test_a_landed_range_is_not_reviewed_by_a_closed_reviewer(project, reviewers, capsys):
    root = project["root"]
    _land(root, "a.py", "value = 0\n", "base")
    _land(root, "a.py", "value = 1\n", "next")
    cfg = _chain(project, reviewers("one"))
    _close(cfg, "one")

    assert cli.cmd_review(cfg, _args(commits="HEAD~1..HEAD")) == 3
    assert reviewers.calls("one") == 0


@pytest.mark.skipif(os.name == "nt", reason="a linked worktree's pointer is written by git alike; POSIX covers it")
def test_a_linked_worktree_and_the_worktree_of_polyctl_prove_read_the_projects_marks(project, reviewers, tmp_path):
    root = project["root"]
    cfg = _chain(project, reviewers("one"))
    _close(cfg, "one")
    for folder in ("lanes", "polyctl-prove-x"):
        tree = str(tmp_path / folder / "tree")
        subprocess.run([A.git_binary(), "worktree", "add", "--detach", "-q", tree], cwd=root, check=True)
        os.makedirs(os.path.join(tree, ".polyctl"), exist_ok=True)
        assert "closed until a person opens it" in cli._closed_reason(tree, "one"), folder


# ---- K7: the probe and doctor --------------------------------------------------------------------------------------

def test_the_probe_does_not_call_a_closed_reviewer_and_says_it_is_closed(project, reviewers, capsys):
    cfg = _chain(project, reviewers("one", FAILS), reviewers("two"), reviewers("three"))
    _close(cfg, "two")

    probe = cli._reviewer_probe(cfg)

    assert not probe["ok"] and probe["kind"] == "closed" and probe["route"] == "two"
    text = cli._reviewer_probe_text(probe)
    assert text.startswith("closed, not called — two: closed until a person opens it") and "one: exited 17" in text
    assert reviewers.calls("two") == reviewers.calls("three") == 0


def test_doctor_calls_no_closed_reviewer_and_shows_each_wherever_it_stands(project, reviewers, capsys):
    echoes = "print(sys.argv[-1].splitlines()[-1])"
    cfg = _chain(project, reviewers("one", echoes), reviewers("two", echoes))
    args = cli.build_parser().parse_args(["doctor"])
    _close(cfg, "two")
    capsys.readouterr()

    cli.cmd_doctor(cfg, args)

    out = _plain(capsys)
    assert "reviewer probe  ok — one" in out                # the probe never came to the closed fallback
    assert re.search(r"closed +two: closed until a person opens it: its quota is kept", out)
    assert reviewers.calls("two") == 0

    _close(cfg, "one")
    before = reviewers.calls("one")
    capsys.readouterr()
    cli.cmd_doctor(cfg, args)
    assert "reviewer probe  closed, not called — one: " in _plain(capsys)
    assert reviewers.calls("one") == before and reviewers.calls("two") == 0


# ---- K8: it opens by itself, and a mark that cannot be read closes -------------------------------------------------

@pytest.mark.skipif(not hasattr(time, "tzset"), reason="this platform sets no time zone for one process")
@pytest.mark.parametrize("zone, offset", [("XXX-3", "+03:00"), ("XXX5", "-05:00"), ("UTC0", "+00:00")])
def test_the_end_date_is_closed_whole_on_this_machines_clock(project, reviewers, monkeypatch, capsys, zone, offset):
    monkeypatch.setenv("TZ", zone)
    time.tzset()
    try:
        cfg = _chain(project, reviewers("one"))
        _close(cfg, "one", "--until", "2098-12-18")
        assert f"opening by itself at 2098-12-19 00:00 {offset}" in _plain(capsys)
        opens = datetime.fromisoformat(f"2098-12-19T00:00:00{offset}").timestamp()
        monkeypatch.setenv("TZ", "YYY-9")              # the machine travels; the moment does not
        time.tzset()
        assert cli._closed_reason(project["root"], "one", now=opens - 1)
        assert cli._closed_reason(project["root"], "one", now=opens) is None
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="this platform sets no time zone for one process")
def test_a_day_whose_midnight_the_clocks_skip_still_ends(project, reviewers, monkeypatch):
    monkeypatch.setenv("TZ", "XXX4YYY,M9.1.0/0,M4.1.0/0")   # the clocks go from 00:00 to 01:00 on a September Sunday
    time.tzset()
    try:
        _, opens = cli._closed_until("2098-09-06")
        mark = {"why": "w", "until": "2098-09-06", "opens": opens.isoformat()}
        assert opens.date().isoformat() == "2098-09-07"
        assert cli._mark_reason("one", mark, now=opens.timestamp() - 1).startswith("closed through 2098-09-06")
        assert cli._mark_reason("one", mark, now=opens.timestamp()) is None
    finally:
        monkeypatch.undo()
        time.tzset()


def test_a_reviewer_whose_end_date_has_passed_is_called_again_with_nobodys_help(project, reviewers, capsys):
    root = project["root"]
    _repo_with_change(root)
    cfg = _chain(project, reviewers("one"))
    _close(cfg, "one", "--until", TOMORROW)
    assert cli.cmd_review(cfg, _args()) == 3 and reviewers.calls("one") == 0
    ended = json.load(open(_marks_file(root), encoding="utf-8"))
    opened = datetime.combine(date.today(), datetime.min.time()).astimezone()
    ended["closed"]["one"].update(until=(date.today() - timedelta(days=1)).isoformat(), opens=opened.isoformat())
    json.dump(ended, open(_marks_file(root), "w", encoding="utf-8"))

    assert cli.cmd_review(cfg, _args()) == 0

    assert reviewers.calls("one") > 0
    capsys.readouterr()
    assert _polyctl(cfg) == 0 and re.search(r"one +open", _plain(capsys))


@pytest.mark.parametrize("held, says", [
    ("", "the marks cannot be read"), ("{", "the marks cannot be read"), ("[]", "holds no table"),
    ('{"closed": []}', "holds no table"),
    ('{"closed": {"one": null}}', "the mark is not a table"),
    ('{"closed": {"one": {"until": null, "opens": null}}}', "the mark holds no reason"),
    ('{"closed": {"one": {"why": "w", "until": "2020-01-01"}}}', "the mark's end date cannot be read"),
    ('{"closed": {"one": {"why": "w", "until": "2020-01-01", "opens": "2020-01-02T00:00:00"}}}', "end date cannot be read"),
    ('{"closed": {"one": {"why": "w", "until": "2099-01-01", "opens": "2020-01-02T00:00:00+00:00"}}}',
     "end date cannot be read"),
    ('{"closed": {"one": {"why": "w", "until": 5, "opens": 5}}}', "end date cannot be read"),
])
def test_a_mark_that_cannot_be_read_closes_and_says_what_is_wrong(project, reviewers, capsys, held, says):
    root = project["root"]
    _repo_with_change(root)
    cfg = _chain(project, reviewers("one"))
    _close(cfg, "one")
    with open(_marks_file(root), "w", encoding="utf-8") as fh:
        fh.write(held)
    capsys.readouterr()

    assert cli.cmd_review(cfg, _args()) == 3

    out = _plain(capsys)
    assert reviewers.calls("one") == 0
    assert "one is not called: counted as closed" in out and says in out and "polyctl reviewer open" in out
    # No agent's close writes over what it cannot read, and a person opens it.
    assert _polyctl(cfg, "close", "one", "--why", "w", "--until", TOMORROW) == 1
    assert _polyctl(cfg, "open", "--all", "--by", "Ada") == 0
    assert cli._closed_reason(root, "one") is None


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes on this platform")
def test_a_pipe_a_folder_or_a_dangling_link_in_the_marks_place_closes_and_never_waits(project, tmp_path):
    root, path = project["root"], _marks_file(project["root"])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    for make, gone in ((os.mkfifo, os.unlink), (os.mkdir, os.rmdir),
                       (lambda at: os.symlink(str(tmp_path / "nowhere"), at), os.unlink)):
        make(path)
        assert cli._closed_reason(root, "one").startswith("counted as closed")
        gone(path)
    assert cli._closed_reason(root, "one") is None


# ---- K9: with none closed, nothing changes -------------------------------------------------------------------------

def test_with_no_reviewer_closed_a_failing_one_still_hands_over(project, reviewers, capsys):
    _repo_with_change(project["root"])
    cfg = _chain(project, reviewers("one", FAILS), reviewers("two"))

    assert cli.cmd_review(cfg, _args()) == 0

    out = _plain(capsys)
    assert reviewers.calls("two") > 0 and "closed" not in out
    assert not os.path.exists(_marks_file(project["root"]))


def test_a_mark_on_a_reviewer_the_walk_does_not_come_to_changes_nothing(project, reviewers):
    _repo_with_change(project["root"])
    cfg = _chain(project, reviewers("one"), reviewers("two"))
    _close(cfg, "two")

    assert cli.cmd_review(cfg, _args()) == 0
    assert reviewers.calls("one") > 0 and reviewers.calls("two") == 0


# ---- who may, and what is taken ------------------------------------------------------------------------------------

def test_an_agent_may_close_and_only_a_person_may_open(project, reviewers, monkeypatch, capsys):
    root = project["root"]
    cfg = _chain(project, reviewers("one"), reviewers("two"))
    monkeypatch.setenv("AI_AGENT", "1")
    _close(cfg, "one")
    assert _polyctl(cfg, "open", "one", "--by", "Ada") == 2
    assert "shows an agent harness" in _plain(capsys)
    monkeypatch.delenv("AI_AGENT")
    for by in ([], ["--by", "architect"], ["--by", "one"], ["--by", "kiro"]):
        assert _polyctl(cfg, "open", "one", *by) == 2
    monkeypatch.setenv("POLYCTL_ROLE", "implementer")
    assert _polyctl(cfg, "open", "one", "--by", "Ada") == 2
    monkeypatch.delenv("POLYCTL_ROLE")
    assert cli._closed_reason(root, "one")

    assert _polyctl(cfg, "open", "one", "--by", "Ada") == 0

    assert cli._closed_reason(root, "one") is None
    assert _polyctl(cfg, "open", "one", "--by", "Ada") == 1     # nothing left to open
    titles = [json.loads(line)["title"] for line in
              open(os.path.join(root, ".polyctl", "ledger", "notices.jsonl"), encoding="utf-8")]
    assert titles == ["reviewer closed", "reviewer opened"]


def test_closing_again_only_makes_a_mark_longer(project, reviewers, capsys):
    root = project["root"]
    cfg = _chain(project, reviewers("one"))
    later = (date.today() + timedelta(days=9)).isoformat()
    _close(cfg, "one", "--until", TOMORROW)
    _close(cfg, "one", "--until", later)
    for shorter in (TOMORROW, later):
        assert _polyctl(cfg, "close", "one", "--why", "other", "--until", shorter) == 1
    assert "closed through " + later in cli._closed_reason(root, "one")
    _close(cfg, "one")
    assert _polyctl(cfg, "close", "one", "--why", "other", "--until", later) == 1
    assert _polyctl(cfg, "close", "one", "--why", "other") == 1
    assert cli._closed_reason(root, "one") == "closed until a person opens it: its quota is kept for the release"


@pytest.mark.parametrize("until", ["tomorrow", "18.12.2098", "12/18/2098", "2098-12-18T09:00", "2098-13-01", "2098-02-30",
                                   "20981218", "2098-W51-4", " 2098-12-18", "٢٠٩٨-١٢-١٨", "9999-12-31", "2020-01-01", ""])
def test_only_a_whole_day_that_has_not_passed_is_an_end_date(project, reviewers, capsys, until):
    cfg = _chain(project, reviewers("one"))
    assert _polyctl(cfg, "close", "one", "--why", "w", "--until", until) == 2
    assert "not closed" in _plain(capsys) and not os.path.exists(_marks_file(project["root"]))


def test_today_is_an_end_date_and_is_closed_to_its_end(project, reviewers):
    cfg = _chain(project, reviewers("one"))
    _close(cfg, "one", "--until", date.today().isoformat())
    assert cli._closed_reason(project["root"], "one")


def test_a_close_that_would_close_nothing_is_refused(project, reviewers, capsys):
    cfg = _chain(project, reviewers("one"), reviewers("two"))
    assert _polyctl(cfg, "close", "oen", "--why", "w") == 2
    assert "no reviewer of this project is named oen; it has one, two" in _plain(capsys)
    for words in (["close", "one"], ["close", "--why", "w"], ["close", "one", "--all", "--why", "w"],
                  ["close", "one", "--why", "w" * 201], ["status", "one"], ["--why", "w"], ["open", "--by", "Ada"],
                  ["open", "one", "--all", "--by", "Ada"]):
        assert _polyctl(cfg, *words) == 2, words
    assert not os.path.exists(_marks_file(project["root"]))


def test_a_secret_in_the_reason_is_not_kept(project, reviewers):
    cfg = _chain(project, reviewers("one"))
    _close(cfg, "one", why="token ghp_" + "a" * 36)
    assert "ghp_" not in open(_marks_file(project["root"]), encoding="utf-8").read()


def test_two_closes_at_once_keep_both_marks(project, reviewers):
    """Each reads the marks again under their lock before it writes."""
    root = project["root"]
    cfg = _chain(project, reviewers("one"), reviewers("two"))
    _configure(root, cfg)
    env = dict(os.environ, HOME=A.HOME, USERPROFILE=A.HOME, PYTHONPATH=SRC)
    os.makedirs(os.path.join(A.HOME, ".polyctl"), exist_ok=True)
    with storage._exclusive_lock(A.project_file(root, "closed-reviewers-lock")):
        started = [subprocess.Popen([sys.executable, "-m", "polyctl", "-C", root, "reviewer", "close", name, "--why", "w"],
                                    env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) for name in ("one", "two")]
        time.sleep(1)
    said = [proc.communicate(timeout=60)[0] for proc in started]
    assert [proc.returncode for proc in started] == [0, 0], said
    assert set(json.load(open(_marks_file(root), encoding="utf-8"))["closed"]) == {"one", "two"}


def test_no_grant_polyctl_checks_admits_opening_a_reviewer():
    assert ("opens a closed reviewer", "polyctl reviewer open r --by p") in AL.FORBIDDEN
    for rule in ("Bash(polyctl reviewer:*)", "Bash(polyctl reviewer open one --by Ada)", "Bash(polyctl reviewer open --all --by Ada)"):
        assert any(found[0] == "opens a closed reviewer"
                   for found in AL.problems(["claude", "--allowedTools", rule])), rule
    for rule in ("Bash(polyctl review:*)", "Bash(polyctl reviewer close:*)", "Bash(polyctl reviewer status)"):
        assert not any(found[0] == "opens a closed reviewer" for found in AL.problems(["claude", "--allowedTools", rule])), rule


def test_removing_a_project_removes_its_marks():
    assert {"closed-reviewers-k.json", "closed-reviewers-k.lock"} <= set(A.project_file_names("k"))
