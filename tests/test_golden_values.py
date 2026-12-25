"""Golden values for the functions that turn a clock, a quota or a count into a decision (#41).

The costliest failures of 2026-09-07 were pure functions with a wrong answer: a reset at
21:20 read at 21:37 became 21:20 the next day, a credit projection ran across two
accounts, and a round counter counted every review at a HEAD. Each function below has
its table here - input and expected value, the awkward cases included - and the number
of branches it had when the table was written. A function that gains a branch fails
`test_no_golden_function_gains_a_branch_without_a_row` until the table gains rows for it
and the count is brought up to date.
"""
import ast
import inspect
import os
import textwrap
import time

import pytest

from polyctl import cli, lib as A, watchdog as W
from tests.test_round_ledger import _review, _running

HOUR = 3600
DAY = 86400


def _at(text):
    return time.mktime(time.strptime(text, "%Y-%m-%d %H:%M"))


# ── watchdog.parse_reset: a provider message to the time the window reopens ──
PARSE_RESET = [
    # (message, written at, window, expected)
    ("usage limit reached, resets in 4h 43m", "2026-09-07 17:00", None, "+4:43"),
    ("rate limited · resets in 90s", "2026-09-07 17:00", None, "+0:01:30"),
    ("resets in 2h 5m 10s", "2026-09-07 17:00", None, "+2:05:10"),
    ("You've hit your session limit · resets 9:20pm", "2026-09-07 17:48", 5 * HOUR, "2026-09-07 21:20"),
    # the defect: read after the reset, it is the reset that passed, not tomorrow's
    ("You've hit your session limit · resets 9:20pm", "2026-09-07 21:37", 5 * HOUR, "2026-09-07 21:20"),
    ("resets 12:10am", "2026-09-07 23:30", 5 * HOUR, "2026-09-08 00:10"),            # spans midnight
    ("resets 12am", "2026-09-07 10:00", None, "2026-09-08 00:00"),
    ("resets 12pm", "2026-09-07 09:00", None, "2026-09-07 12:00"),
    ("resets 4am (Europe/Istanbul)", "2026-09-07 03:00", None, "2026-09-07 04:00"),
    ("resets at 16", "2026-09-07 15:00", None, "2026-09-07 16:00"),
    ("You've hit your weekly limit · resets Sep 14 at 4am (Europe/Istanbul)", "2026-09-10 12:00", 5 * HOUR,
     "2026-09-14 04:00"),
    ("You've hit your weekly limit · resets Jan 2 at 9:30pm", "2026-12-30 08:00", None, "2027-01-02 21:30"),
    ("weekly limit, resets September 3", "2026-09-01 08:00", None, "2026-09-03 00:00"),
    ("usage limit reached", "2026-09-07 17:00", None, None),
    # a week's clock-only reset, past when it was written: read within the week, it is the next day's
    ("You've hit your weekly limit · resets 4am", "2026-09-10 12:00", 7 * DAY, "2026-09-11 04:00"),
    # keyflip's reading of a weekly window counts days
    ("Claude (Anthropic) 100%  weekly  resets in 3d 4h", "2026-09-10 12:00", None, "+76:00"),
]


@pytest.mark.parametrize("message,written,window,expected", PARSE_RESET)
def test_parse_reset_golden_values(message, written, window, expected):
    now = _at(written)
    got = W.parse_reset(message, now=now, window=window)
    if expected is None:
        assert got is None
    elif expected.startswith("+"):
        parts = [int(part) for part in expected[1:].split(":")] + [0]
        assert got == now + parts[0] * HOUR + parts[1] * 60 + parts[2]
    else:
        assert got == _at(expected)


# ── watchdog.quota_block_until: a quota error read from the wake log to the end of its block ──
NOW = 1_800_000_000
QUOTA_BLOCK = [
    # (case, error, the reset a spent provider window states, expected)
    ("no error", None, None, None),
    ("an error that is not quota", {"kind": "binary", "at": NOW}, None, None),
    ("a named reset still ahead", {"kind": "quota", "at": NOW - HOUR, "resets_at": NOW + HOUR}, None, NOW + HOUR),
    ("no named reset: one window after it was written", {"kind": "quota", "at": NOW - HOUR}, None, NOW + 4 * HOUR),
    ("a named reset already passed", {"kind": "quota", "at": NOW - 2 * HOUR, "resets_at": NOW - HOUR}, None, None),
    ("no named reset, written a window ago", {"kind": "quota", "at": NOW - 6 * HOUR}, None, None),
    ("no time written: a window from now", {"kind": "quota"}, None, NOW + 5 * HOUR),
    # a stated reset only ever moves the end later
    ("a stated reset later than the named one", {"kind": "quota", "at": NOW - HOUR, "resets_at": NOW + HOUR},
     NOW + 3 * DAY, NOW + 3 * DAY),
    ("a stated reset sooner than the named one", {"kind": "quota", "at": NOW - HOUR, "resets_at": NOW + 2 * HOUR},
     NOW + HOUR, NOW + 2 * HOUR),
    ("a stated reset beyond the window of a stop that named none", {"kind": "quota", "at": NOW - HOUR},
     NOW + DAY, NOW + DAY),
    ("a stated reset holds a stop whose own window is over", {"kind": "quota", "at": NOW - 6 * HOUR},
     NOW + HOUR, NOW + HOUR),
    ("a stated reset already passed", {"kind": "quota", "at": NOW - HOUR}, NOW - 60, NOW + 4 * HOUR),
    ("a stated reset holds no error that is not quota", {"kind": "binary", "at": NOW}, NOW + DAY, None),
    # a weekly or monthly limit that named no reset, stopped on by wakes in a row (ARCHITECT-WAKE-QUOTA-2)
    ("the first wake a weekly limit without a reset stops: one window",
     {"kind": "quota", "at": NOW - HOUR, "text": "hit your weekly limit", "streak": 1}, None, NOW + 4 * HOUR),
    ("the third in a row: four windows", {"kind": "quota", "at": NOW - HOUR, "text": "hit your weekly limit",
                                          "streak": 3}, None, NOW + 19 * HOUR),
    ("the tenth in a row: no longer than the week", {"kind": "quota", "at": NOW - HOUR,
                                                    "text": "hit your weekly limit", "streak": 10}, None,
     NOW - HOUR + 7 * DAY),
    ("a run with a named reset: the reset, not the run", {"kind": "quota", "at": NOW - HOUR, "resets_at": NOW + HOUR,
                                                         "text": "hit your weekly limit", "streak": 5}, None, NOW + HOUR),
]


@pytest.mark.parametrize("case,err,stated,expected", QUOTA_BLOCK)
def test_quota_block_until_golden_values(case, err, stated, expected):
    assert W.quota_block_until(err, now=NOW, stated=stated) == expected, case


# ── watchdog.limit_window: a usage-limit message to the length of the limit it names ──
LIMIT_WINDOW = [
    ("You've hit your weekly limit · resets Sep 14 at 4am (Europe/Istanbul)", 7 * DAY),
    ("You've hit your Weekly limit · resets 4am", 7 * DAY),
    ("You've hit your monthly limit", 31 * DAY),
    ("You've hit your session limit · resets 4:30am (Europe/Istanbul)", 5 * HOUR),
    ("usage limit reached, resets in 4h 43m", 5 * HOUR),
    ("biweekly usage limit reached", 5 * HOUR),               # a period inside another word is not one
    ("", 5 * HOUR),
    (None, 5 * HOUR),
]


@pytest.mark.parametrize("message,expected", LIMIT_WINDOW)
def test_limit_window_golden_values(message, expected):
    assert W.limit_window(message) == expected, message


# ── watchdog.architect_quota_until: a stop and the machine's reading of its provider to the end of its block ──
SPENT_WEEK = {"pct": 100, "raw": "Claude (Anthropic) 100%  weekly  resets in 3d 4h"}
ARCHITECT_QUOTA = [
    # (case, the architect's command, the stop read from its log, the provider's reading, expected)
    ("no stop", ["claude"], None, SPENT_WEEK, None),
    ("a stop that is not a limit", ["claude"], {"kind": "session", "at": NOW - HOUR}, SPENT_WEEK, None),
    ("no reading: the stop's own block", ["claude"], {"kind": "quota", "at": NOW - HOUR}, None, NOW + 4 * HOUR),
    ("a spent weekly window states its reset", ["claude"], {"kind": "quota", "at": NOW - HOUR}, SPENT_WEEK,
     NOW + 3 * DAY + 4 * HOUR),
    ("a spent window at the gate's own percent", ["/agents/claude"], {"kind": "quota", "at": NOW - HOUR},
     {"pct": 97, "raw": "Claude (Anthropic) 97%  5h  resets in 4h 30m"}, NOW + 4 * HOUR + 30 * 60),
    ("a window with headroom says nothing of the stop", ["claude"], {"kind": "quota", "at": NOW - HOUR},
     {"pct": 12, "raw": "Claude (Anthropic) 12%  5h  resets in 10h"}, NOW + 4 * HOUR),
    ("a spent window that states no reset", ["claude"], {"kind": "quota", "at": NOW - HOUR},
     {"pct": 100, "raw": "Claude (Anthropic) 100%  weekly"}, NOW + 4 * HOUR),
    ("a reading without its line", ["claude"], {"kind": "quota", "at": NOW - HOUR}, {"pct": 100}, NOW + 4 * HOUR),
    ("a reading without its percent", ["claude"], {"kind": "quota", "at": NOW - HOUR},
     {"raw": "Claude (Anthropic) weekly  resets in 3d 4h"}, NOW + 4 * HOUR),
    ("a command no adapter names a provider for", ["some-other-cli"], {"kind": "quota", "at": NOW - HOUR},
     SPENT_WEEK, NOW + 4 * HOUR),
]


@pytest.mark.parametrize("case,argv,err,reading,expected", ARCHITECT_QUOTA)
def test_architect_quota_until_golden_values(case, argv, err, reading, expected, monkeypatch):
    # The reading is the provider's the command spends, as claude-code.json's `quota` block names it.
    monkeypatch.setattr(A, "provider_window", lambda name: reading if name == "claude" else None)
    assert W.architect_quota_until(err, argv, now=NOW) == expected, case


# ── lib.burn_rate: credit readings to a projection ──
ADAPTER = "kiro"         # the adapter whose readings are asked for; a fourth element is the one a reading came through,
#                          and a fifth when its plan renews


def _samples(root, rows):
    for at, used, account, *through in rows:
        A.record_credit_sample(root, used, 10_000, reset_at=through[1] if len(through) > 1 else NOW + 30 * DAY,
                               account=account, at=at,
                               adapter=through[0] if through else ADAPTER)


BURN_RATE = [
    ("no readings", [], None),
    ("one reading", [(NOW - HOUR, 100, "acct-a")], None),
    ("two readings an hour apart", [(NOW - 2 * HOUR, 100, "acct-a"), (NOW - HOUR, 200, "acct-a")], None),
    ("four hours, 400 used", [(NOW - 5 * HOUR, 100, "acct-a"), (NOW - HOUR, 500, "acct-a")],
     {"per_day": 2400.0, "remaining": 9500.0, "before_reset": True, "account": "acct-a"}),
    ("nothing spent", [(NOW - 5 * HOUR, 100, "acct-a"), (NOW - HOUR, 100, "acct-a")],
     {"per_day": 0.0, "days_left": None, "before_reset": False}),
    ("the limit already exceeded", [(NOW - 5 * HOUR, 12_000, "acct-a"), (NOW - HOUR, 12_503, "acct-a")],
     {"remaining": 0.0, "days_left": 0.0, "before_reset": True}),
    # the defect: the old account's cumulative figure is not the new account's spend
    ("an account switch starts a new series",
     [(NOW - 30 * HOUR, 6_797, "acct-old"), (NOW - 20 * HOUR, 12_503, "acct-old"), (NOW - HOUR, 417, "acct-new")],
     None),
    ("the new account's own series",
     [(NOW - 30 * HOUR, 6_797, "acct-old"), (NOW - 20 * HOUR, 12_503, "acct-old"),
      (NOW - 9 * HOUR, 400, "acct-new"), (NOW - HOUR, 417, "acct-new")],
     {"per_day": 51.0, "before_reset": False, "account": "acct-new"}),
    ("a plan that renewed is measured from there",
     [(NOW - 30 * HOUR, 9_000, "acct-a", ADAPTER, NOW - 12 * HOUR), (NOW - 9 * HOUR, 100, "acct-a"),
      (NOW - HOUR, 1_100, "acct-a")],
     {"per_day": 3000.0, "remaining": 8900.0, "before_reset": True}),
    ("a plan that renewed, read once since",
     [(NOW - 30 * HOUR, 9_000, "acct-a", ADAPTER, NOW - 12 * HOUR), (NOW - HOUR, 100, "acct-a")], None),
    ("a renewal told by the figure alone, the reading not saying when it renews",
     [(NOW - 30 * HOUR, 9_000, "acct-a", ADAPTER, None), (NOW - 9 * HOUR, 100, "acct-a"), (NOW - HOUR, 1_100, "acct-a")],
     {"per_day": 3000.0, "before_reset": True}),
    ("a figure corrected downwards in the same period is no renewal",
     [(NOW - 25 * HOUR, 500, "acct-a"), (NOW - 9 * HOUR, 490, "acct-a"), (NOW - HOUR, 700, "acct-a")],
     {"per_day": 200.0, "before_reset": False}),
    ("a reading that does not name its account", [(NOW - 5 * HOUR, 100, "acct-a"), (NOW - HOUR, 500, None)], None),
    ("readings older than the window", [(NOW - 80 * HOUR, 100, "acct-a"), (NOW - 75 * HOUR, 9_000, "acct-a")],
     None),
    # the defect: another harness's readings in the same ledger are not this implementer's account
    ("another adapter's readings", [(NOW - 5 * HOUR, 100, "acct-a", "other"), (NOW - HOUR, 500, "acct-a", "other")],
     None),
    ("another adapter's newer reading ends no series of this one's",
     [(NOW - 5 * HOUR, 100, "acct-a"), (NOW - HOUR, 500, "acct-a"), (NOW - HOUR / 2, 9_000, "acct-b", "other")],
     {"per_day": 2400.0, "remaining": 9500.0, "account": "acct-a"}),
    ("a reading that does not name its adapter",
     [(NOW - 5 * HOUR, 100, "acct-a", None), (NOW - HOUR, 500, "acct-a", None)], None),
]


@pytest.mark.parametrize("case,rows,expected", BURN_RATE)
def test_burn_rate_golden_values(case, rows, expected, project):
    _samples(project["root"], rows)
    got = A.burn_rate(project["root"], ADAPTER, now=NOW)
    if expected is None:
        assert got is None, case
    else:
        assert got is not None, case
        assert {key: (round(got[key], 3) if isinstance(got[key], float) else got[key])
                for key in expected} == expected, case


# ── cli._credits_problem: a reading and a projection to one doctor finding ──
CREDITS_PROBLEM = [
    ("nothing read", None, None, None),
    ("under the limit, no projection", None, {"used": 400.0, "limit": 10_000.0, "account": "acct-a"}, None),
    ("exhausted, account named", None, {"used": 12_503.0, "limit": 10_000.0, "account": "acct-a"},
     "credits exhausted at the last reading: 12503/10000 (account acct-a)"),
    ("exhausted, account not named", None, {"used": 12_503.0, "limit": 10_000.0},
     "credits exhausted at the last reading: 12503/10000 (account not named by the reading)"),
    ("runs out before the reset",
     {"before_reset": True, "exhausts_at": _at("2026-09-20 12:00"), "per_day": 2400.0, "account": "acct-a"},
     {"used": 500.0, "limit": 10_000.0, "account": "acct-a"},
     "credits run out 20 Sep, before the reset (2400/day, account acct-a)"),
    ("lasts past the reset", {"before_reset": False, "account": "acct-a"},
     {"used": 500.0, "limit": 10_000.0, "account": "acct-a"}, None),
    ("exhausted, the reset it names still ahead", None,
     {"used": 12_503.0, "limit": 10_000.0, "account": "acct-a", "reset_at": time.time() + 10 * DAY},
     "credits exhausted at the last reading: 12503/10000 (account acct-a)"),
    ("exhausted, read before a reset that has passed", None,
     {"used": 12_503.0, "limit": 10_000.0, "account": "acct-a", "reset_at": _at("2026-09-01 03:00")}, None),
    ("exhausted, a reset that is no known end", None,
     {"used": 12_503.0, "limit": 10_000.0, "account": "acct-a", "reset_at": "2026-10-01"},
     "credits exhausted at the last reading: 12503/10000 (account acct-a)"),
]


@pytest.mark.parametrize("case,projection,last,expected", CREDITS_PROBLEM)
def test_credits_problem_golden_values(case, projection, last, expected):
    got = cli._credits_problem(projection, last)
    if expected is None:
        assert got is None, case
    else:
        assert got[0] == "credits-exhaust" and got[1].startswith(expected), (case, got)


# ── lib.rounds: reviews to rounds spent on the running slice, or on the slice asked about ──
ROUNDS = [
    # the defect: other slices' reviews at the same HEAD are not this slice's rounds
    ("other slices at the same HEAD", "R2", [("NEEDS_CHANGES", "R1")] * 3 + [("NEEDS_CHANGES", "R2")], 1, None),
    ("an approval ends the count", "R2", [("NEEDS_CHANGES", "R2"), ("APPROVED", "R2")], 0, None),
    ("a review that did not take place", "R2", [("NEEDS_CHANGES", "R2"), ("UNAVAILABLE", "R2")], 1, None),
    ("nothing running", None, [("NEEDS_CHANGES", "R2")], 0, None),
    # `polyctl slice status` asks about any slice: its own reviews count, whichever runs (SLICE-LIFECYCLE)
    ("a slice asked about that is not running", "R1", [("NEEDS_CHANGES", "R2")] * 2 + [("NEEDS_CHANGES", "R1")],
     2, "R2"),
    # TRIAGE-1-MEDIUM: only a recorded approval can reset rounds; legacy
    # rejections count only before the ledger began, never as fresh events.
    ("a legacy approval ends nothing", "R2",
     [("NEEDS_CHANGES", "R2"), ("APPROVED", "R2", {"legacy": True, "at": NOW + 10})], 1, None),
    ("a rejection before the ledger still counts", "R2",
     [("NEEDS_CHANGES", "R2", {"legacy": True, "at": NOW - 10}), ("NEEDS_CHANGES", "R2")], 2, None),
    ("a rejection at the ledger start is not legacy", "R2",
     [("NEEDS_CHANGES", "R2"), ("NEEDS_CHANGES", "R2", {"legacy": True})], 1, None),
    ("a rejection after the ledger start is not legacy", "R2",
     [("NEEDS_CHANGES", "R2"), ("NEEDS_CHANGES", "R2", {"legacy": True, "at": NOW + 10})], 1, None),
    # Ledger order remains authoritative when the wall clock moves backwards.
    ("a later approval with an earlier clock ends the count", "R2",
     [("NEEDS_CHANGES", "R2"), ("APPROVED", "R2", {"at": NOW - 10})], 0, None),
    ("a later rejection with an earlier clock starts a round", "R2",
     [("APPROVED", "R2"), ("NEEDS_CHANGES", "R2", {"at": NOW - 10})], 1, None),
    # A clock step across re-specification cannot hide a later recorded approval (TRIAGE-1-MEDIUM).
    ("a later approval predating re-specification still ends the count", "R2",
     [("NEEDS_CHANGES", "R2", {"at": NOW + 10, "respec": NOW}),
      ("APPROVED", "R2", {"at": NOW - 10})], 0, None),
]


@pytest.mark.parametrize("case,running,reviews,expected,asked", ROUNDS)
def test_rounds_golden_values(case, running, reviews, expected, asked, project, monkeypatch):
    if running:
        _running(project["root"], running)
    for index, (verdict, slice_id, *options) in enumerate(reviews):
        options = options[0] if options else {}
        if "respec" in options:
            monkeypatch.setattr(A, "respecified_at", lambda *args, at=options["respec"]: at)
        at = options.get("at", NOW)
        monkeypatch.setattr(time, "time", lambda: at)
        if options.get("legacy"):
            evidence = {"schema": 2, "kind": "index-candidate", "authorizable": True, "slice": slice_id}
            path = os.path.join(project["root"], "semantic-review", f"legacy-{index}.md")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(f"# review\n\nVERDICT: {verdict}\n\n{A.review_evidence_line(evidence)}\n")
            os.utime(path, (at, at))
        else:
            _review(project["root"], verdict, slice_id=slice_id)
    item = {"id": asked, "title": "", "notes": {}} if asked else None
    assert A.rounds(project["root"], "semantic-review", item) == expected, case


# ── the tables keep up with the functions ──
GOLDEN = {
    W.parse_reset: (PARSE_RESET, 10),
    W._reset_clock: (PARSE_RESET, 6),
    W.quota_block_until: (QUOTA_BLOCK, 9),
    W.limit_window: (LIMIT_WINDOW, 2),
    W.architect_quota_until: (ARCHITECT_QUOTA, 7),
    A.burn_rate: (BURN_RATE, 16),
    cli._credits_problem: (CREDITS_PROBLEM, 12),
    A.rounds: (ROUNDS, 38),
}


def _branches(function):
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.If, ast.IfExp, ast.For, ast.While, ast.ExceptHandler)):
            count += 1
        elif isinstance(node, ast.BoolOp):
            count += len(node.values) - 1
        elif isinstance(node, ast.comprehension):
            count += len(node.ifs)
    return count


@pytest.mark.parametrize("function", list(GOLDEN), ids=lambda f: f.__name__)
def test_no_golden_function_gains_a_branch_without_a_row(function):
    table, recorded = GOLDEN[function]
    branches = _branches(function)
    assert branches == recorded, (
        f"{function.__module__}.{function.__name__} has {branches} branches, its golden table was written "
        f"for {recorded}: add rows for what changed, then set the count to {branches}")
    assert table
