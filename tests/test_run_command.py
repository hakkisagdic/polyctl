"""`polyctl run` hands the implementer one job, through the watchdog's own path to a turn (RUN-COMMAND).

docs/models.md had shown `polyctl run "<prompt>"` for months with a note that nothing built it, and a program that had
found a job had no command to hand it over with: `board add`, `slice start` and a wait for the watchdog are steps for
a person, and none of them answers how the turn ended. These tests hold the command to three things: it starts the turn
a nudge starts and nothing beside one that runs; it admits no job without a boundary; and what it prints and
exits with can be read by a program that knows nothing else of polyctl.
"""
import io
import json
import os
import re
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from polyctl import allowlist as AL, cli, lib as A, watchdog as W
from tests import conftest
from tests.scenarios import World
from tests.standin import program

JOB = "add a subtract function to the calculator\n\nwith a unit test for it"
BOUND = "subtract(5, 3) is 2, and a test says so"


def _args(**given):
    return SimpleNamespace(**dict({"prompt": None, "slice": None, "acceptance": None, "model": None, "effort": None,
                                   "wait": None, "dry_run": False, "json": True}, **given))


def _store(root, cfg):
    with open(os.path.join(root, ".polyctl", "config.json"), "w", encoding="utf-8") as fh:
        json.dump({key: value for key, value in cfg.items() if key != "root"}, fh)


def _board(root):
    with open(os.path.join(root, ".polyctl", "board.md"), encoding="utf-8") as fh:
        return fh.read()


def _run(cfg, capsys, **given):
    """(exit, the JSON document) of one run; standard output holds that document and nothing else."""
    capsys.readouterr()
    code = cli.cmd_run(cfg, _args(**given))
    out = capsys.readouterr().out
    row = json.loads(out)
    assert out.count("\n") == 1 and row["exit"] == code and row["schema"] == "polyctl-run/1"
    return code, row


class _Exited:
    pid, returncode = 4242, 0

    def poll(self):
        return self.returncode


class _Working(_Exited):
    returncode = None


@pytest.fixture
def world(project, monkeypatch, tmp_path):
    """A tree whose implementer is idle, and a harness that is never really started."""
    world = World(project, monkeypatch, tmp_path)
    world.turn, world.env = _Exited, {}

    def popen(argv, **kw):
        world.spawned.append(argv)
        if str(argv[0]).startswith("/agents/"):
            world.env = kw["env"]
        return world.turn()
    monkeypatch.setattr(W.subprocess, "Popen", popen)
    monkeypatch.setattr(W.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(A, "foreign_edits", lambda root, cfg, minutes=15: [])
    world.transcript_age(900)
    return world


def _turns(world):
    return [argv for argv in world.spawned if isinstance(argv, list) and argv and str(argv[0]).startswith("/agents/")]


# ---- a job in, an answer out ----------------------------------------------------------------------------------------

def test_a_job_runs_from_one_command_to_its_commit(project, monkeypatch, tmp_path, capsys):
    """Every process real: the stand-in reads its prompt, writes, commits and ends, and the caller reads what it did."""
    root = project["root"]
    bin_dir = tmp_path / "bin"
    program(bin_dir, "kiro-cli", f"""
import os, subprocess, sys
open("seen.txt", "w", encoding="utf-8").write(os.environ["POLYCTL_ROLE"] + "\\n" + "\\n".join(sys.argv[1:]))
subprocess.run([{conftest.GIT!r}, "add", "seen.txt"], check=True)
subprocess.run([{conftest.GIT!r}, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "x"], check=True)
print("written")
""")
    monkeypatch.setattr(W, "child_path", lambda: os.pathsep.join([str(bin_dir), os.environ["PATH"]]))

    code, row = _run(project, capsys, prompt=JOB, slice="S1", acceptance=BOUND)

    assert (code, row["outcome"], row["slice"], row["state"]) == (0, "ended", "S1", "running")
    assert row["turn"]["exit"] == 0 and row["turn"]["session"] == "resumed"
    head = subprocess.run([conftest.GIT, "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
    assert row["commits"] == [head]
    seen = open(os.path.join(root, "seen.txt"), encoding="utf-8").read()
    assert seen.startswith("implementer\nchat\n--resume-id\ns1\n") and JOB in seen and "slice S1" in seen
    assert f"- [S1] add a subtract function to the calculator · acceptance: {BOUND}" in _board(root)
    assert [(move["from"], move["to"], move["by"]) for move in A.slice_moves(root) if move["slice"] == "S1"][-1] \
        == ("queued", "running", "person")
    with open(row["turn"]["log"], encoding="utf-8") as fh:
        assert "written" in fh.read()


def test_a_turn_that_fails_is_exit_1_with_its_last_words(project, monkeypatch, tmp_path, capsys):
    bin_dir = tmp_path / "bin"
    program(bin_dir, "kiro-cli", "import sys\nprint('not signed in')\nsys.exit(7)\n")
    monkeypatch.setattr(W, "child_path", lambda: os.pathsep.join([str(bin_dir), os.environ["PATH"]]))

    code, row = _run(project, capsys, prompt=JOB, acceptance=BOUND)

    assert (code, row["outcome"]) == (1, "failed") and row["reason"].startswith("the turn exited 7: ")
    assert "not signed in" in row["reason"] and row["turn"]["exit"] == 7 and row["commits"] == []
    st = W.load_state(project["root"])
    assert st["last_error"]["code"] == 7 and "child_pid" not in st      # the watchdog knows why, and waits on nobody


def test_the_command_line_parses_and_prints_for_a_person(world, capsys):
    assert cli.main(["-C", world.root, "run", "--acceptance", BOUND, JOB]) == 0
    out = re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out)
    assert re.match(r"ended  RUN-[0-9a-f]{8}  running\n", out) and "polyctl run --slice RUN-" in out
    with pytest.raises(SystemExit) as stopped:
        cli.main(["-C", world.root, "run", "--wait", "-1", "x"])
    assert stopped.value.code == 2


def test_a_job_on_standard_input(world, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("--fix the parser\n"))
    code, _ = _run(world.cfg, capsys, prompt="-", slice="S1", acceptance=BOUND)
    assert code == 0 and [part for part in _turns(world)[0] if part.endswith("\n\n--fix the parser")]


def test_the_job_is_on_no_command_line_where_the_harness_reads_standard_input(world, monkeypatch, capsys):
    """A command line is open to everyone on the machine for as long as the turn runs."""
    cfg = dict(world.cfg, implementer=dict(world.cfg["implementer"], adapter="claude-code"))
    _store(world.root, cfg)
    which = W.shutil.which
    monkeypatch.setattr(W.shutil, "which", lambda name, path=None, mode=None: "/agents/claude"
                        if os.path.basename(name) == "claude" else which(name, path, mode))
    given = {}
    popen = W.subprocess.Popen

    def seen(argv, **kw):
        if str(argv[0]).startswith("/agents/"):
            given["stdin"] = kw["stdin"].read()
        return popen(argv, **kw)
    monkeypatch.setattr(W.subprocess, "Popen", seen)
    code, row = _run(A.load_config(world.root), capsys, prompt=JOB, slice="S1", acceptance=BOUND)
    turn, = _turns(world)
    assert code == 0, row
    assert not [part for part in turn if "subtract function" in part] and JOB in given["stdin"].decode("utf-8")


# ---- the turn is a nudge's ------------------------------------------------------------------------------------------

def test_the_turn_is_the_nudges_but_for_what_it_is_told(world, capsys):
    world.board("running", f"- [S1] a slice · acceptance: {BOUND} · since: 2026-09-16 09:00")
    world.cycle(dry_run=False)
    assert _run(world.cfg, capsys, slice="S1", prompt="go on")[0] == 0

    nudge, run = _turns(world)
    told = [at for at, (one, other) in enumerate(zip(nudge, run)) if one != other]
    assert len(nudge) == len(run) and len(told) == 1 and run[told[0]].endswith("go on")
    assert world.env["POLYCTL_ROLE"] == "implementer"
    st = W.load_state(world.root)
    assert st["attempts"] == 0 and st["nudge_fingerprint"] and st["last_nudge"]


def test_a_run_is_told_to_the_event_log_as_a_run(world, capsys):
    _run(world.cfg, capsys, prompt=JOB, slice="S1", acceptance=BOUND, model="m-1")
    event, = [row for row in A.read_events() if row["kind"] == "run"]
    assert event["data"] == {"slice": "S1", "model": "m-1", "pid": 4242, "exit": 0}


def test_the_model_and_effort_are_this_turns_alone(world, capsys):
    before = open(os.path.join(world.root, ".polyctl", "config.json"), encoding="utf-8").read()
    code, row = _run(world.cfg, capsys, prompt=JOB, acceptance=BOUND, model="m-1", effort="high")
    turn, = _turns(world)
    assert code == 0 and (row["turn"]["model"], row["turn"]["effort"]) == ("m-1", "high")
    assert turn[-4:] == ["--model", "m-1", "--effort", "high"]
    assert open(os.path.join(world.root, ".polyctl", "config.json"), encoding="utf-8").read() == before


@pytest.mark.parametrize("given, said", [
    ({"effort": "eleven"}, "takes no effort 'eleven'"),
    ({"model": "--trust-all-tools"}, "would be read as a flag"),
])
def test_a_model_or_effort_the_adapter_cannot_take_starts_nothing(world, capsys, given, said):
    code, row = _run(world.cfg, capsys, prompt=JOB, acceptance=BOUND, **given)
    assert (code, row["outcome"]) == (2, "refused") and said in row["reason"]
    assert _turns(world) == [] and "[RUN-" not in _board(world.root)


# ---- no work without its boundary, and no slice but the one asked for -----------------------------------------------

def test_a_job_without_a_boundary_is_refused(world, capsys):
    for given in ({"prompt": JOB}, {"prompt": JOB, "slice": "S9"}, {"acceptance": BOUND},
                  {"prompt": JOB, "acceptance": "  "}, {"prompt": JOB, "acceptance": "a · b"}):
        code, row = _run(world.cfg, capsys, **given)
        assert (code, row["outcome"]) == (2, "refused"), given
    assert _turns(world) == [] and "- [" not in _board(world.root)


def test_the_same_job_twice_is_one_slice(world, capsys):
    _, first = _run(world.cfg, capsys, prompt=JOB, acceptance=BOUND)
    _, second = _run(world.cfg, capsys, prompt=JOB, acceptance=BOUND)
    assert first["slice"] == second["slice"] and _board(world.root).count("- [") == 1 and len(_turns(world)) == 2
    _, other = _run(world.cfg, capsys, prompt=JOB, acceptance="another boundary")
    assert other["slice"] != first["slice"] and other["exit"] == 3          # one slice at a time


@pytest.mark.parametrize("section, line, given, code, said", [
    ("done", "- [S1] a slice", {}, 0, "is done; nothing started"),
    ("verified", "- [S1] a slice", {}, 2, "S1 is verified"),
    ("inbox", "- [S1] a slice", {}, 2, "S1 is inbox"),
    ("blocked", "- [S1] a slice · needs: a decision", {}, 2, "S1 is blocked (a decision)"),
    ("blocked", "- [S1] a slice · needs: quota (resets 26 Sep 04:30)", {}, 3, "parked on quota"),
    ("queued", "- [S1] a slice · acceptance: x · needs: S0", {}, 2, "a run starts only a READY item"),
    ("queued", "- [S1] a slice · acceptance: x · role: architect", {}, 2, "not the implementer's"),
    ("queued", "- [S1] a slice · acceptance: x", {"acceptance": "y"}, 2, "another acceptance boundary"),
    ("running", "- [S2] a slice · acceptance: x · since: 2026-09-16 09:00", {"acceptance": BOUND}, 3, "S2 is running"),
])
def test_what_the_board_says_of_the_slice_decides(world, capsys, section, line, given, code, said):
    world.board(section, line)
    before = _board(world.root)
    got, row = _run(world.cfg, capsys, slice="S1", prompt=JOB, **given)
    assert got == code and said in row["reason"], row
    assert _turns(world) == [] and _board(world.root) == before


def _to_blocked(root):
    path = os.path.join(root, ".polyctl", "board.md")
    board = _board(root).replace("- [S1] a slice · acceptance: x\n", "")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(board.replace("## blocked\n", "## blocked\n- [S1] a slice · needs: a decision\n", 1))


@pytest.mark.parametrize("change, said", [
    (lambda world: world.patch.setattr(W, "harness_config_hold", lambda root: "a hook nobody has seen"), "a hook nobody has seen"),
    (lambda world: _to_blocked(world.root), "S1 is blocked"),
])
def test_what_changed_while_the_rotation_waited_is_read_again(world, monkeypatch, capsys, change, said):
    world.board("queued", "- [S1] a slice · acceptance: x")
    world.patch = monkeypatch

    def rotate(cfg, argv, role):
        change(world)
        return {"ok": True}
    monkeypatch.setattr(A, "rotate_if_exhausted", rotate)
    code, row = _run(world.cfg, capsys, slice="S1", prompt=JOB)
    assert code == 2 and said in row["reason"], row
    assert _turns(world) == []


def test_a_ready_item_is_started_and_the_running_one_needs_no_name(world, capsys):
    world.board("queued", "- [S1] a slice · acceptance: x")
    assert _run(world.cfg, capsys, slice="S1")[1]["state"] == "running"
    assert _run(world.cfg, capsys)[1]["slice"] == "S1" and len(_turns(world)) == 2


@pytest.mark.parametrize("role, code", [("implementer", 2), ("reviewer", 2), ("architect", 0)])
def test_a_turn_hands_out_no_work_unless_it_is_the_architects(world, monkeypatch, capsys, role, code):
    monkeypatch.setenv("POLYCTL_ROLE", role)
    assert _run(world.cfg, capsys, prompt=JOB, acceptance=BOUND)[0] == code
    assert len(_turns(world)) == (code == 0)


# ---- the guards of the cycle ----------------------------------------------------------------------------------------

def _hold(world, mp):
    with open(os.path.join(world.root, ".polyctl", "hold"), "w", encoding="utf-8") as fh:
        json.dump({"by": "ayse", "reason": "mine", "at": time.time()}, fh)


GUARDS = {
    "hold": (_hold, 3, "held by ayse"),
    "turn": (lambda w, mp: w.process(800, ["/agents/kiro-cli", "chat"]), 3, "already in this tree"),
    "person": (lambda w, mp: w.process(801, ["/agents/kiro-cli"], tty="s1", headless=False), 3, "already in this tree"),
    "session": (lambda w, mp: w.transcript_age(5), 3, "has not ended its turn"),
    "headroom": (lambda w, mp: setattr(w, "quota", False), 3, "no headroom"),
    "limit": (lambda w, mp: W.save_state(w.root, {"quota_park": {"items": ["S0"], "until": time.time() + 900}}), 3,
              "usage limit"),
    "provider": (lambda w, mp: mp.setattr(W, "provider_degraded", lambda root: "ThrottlingException"), 3, "degraded"),
    "table": (lambda w, mp: mp.setattr(A, "agent_pids", _unreadable), 3, "process table"),
    "elsewhere": (lambda w, mp: mp.setattr(A, "working_elsewhere", lambda cfg, s: {"name": "other", "age": 3}), 3,
                  "working in other"),
    "harness": (lambda w, mp: w.harness_unseen.append((".kiro/hooks", "changed", "0" * 64)), 2, "nobody has seen"),
    "rotation": (lambda w, mp: mp.setattr(A, "rotate_if_exhausted", lambda *a, **k: {"ok": False, "text": "spent"}), 3,
                 "spent"),
}


def _unreadable(*args, **kwargs):
    raise W.TableUnreadable("test", "the process table did not answer")


@pytest.mark.parametrize("name", sorted(GUARDS))
def test_nothing_starts_where_the_watchdog_would_start_nothing(world, monkeypatch, capsys, name):
    arrange, code, said = GUARDS[name]
    arrange(world, monkeypatch)
    before = _board(world.root)
    got, row = _run(world.cfg, capsys, prompt=JOB, acceptance=BOUND)
    assert got == code and said in row["reason"], row
    assert row["outcome"] == {2: "refused", 3: "not-now"}[code]
    assert _turns(world) == [] and _board(world.root) == before


def test_a_slice_past_its_round_budget_or_its_own_waits_for_the_architect(world, monkeypatch, capsys):
    world.board("running", "- [S1] a slice · acceptance: x · since: 2026-09-16 09:00")
    monkeypatch.setattr(W, "round_budget_state", lambda root, cfg: (9, 4, False))
    code, row = _run(world.cfg, capsys, slice="S1")
    assert code == 2 and "over its round budget (9/4)" in row["reason"]
    monkeypatch.setattr(W, "round_budget_state", lambda root, cfg: (9, 4, True))
    monkeypatch.setattr(W, "slice_budget", lambda root, cfg, dry_run=False: print("DRY RUN: words of a cycle") or dry_run)
    code, row = _run(world.cfg, capsys, slice="S1")
    assert code == 2 and "past the budget it was given" in row["reason"] and _turns(world) == []


def test_a_cycle_and_a_run_take_turns(world, monkeypatch, capsys):
    from polyctl.storage import _exclusive_lock
    monkeypatch.setattr(cli, "RUN_LOCK_SECONDS", 0)
    os.makedirs(W.STATE_DIR, exist_ok=True)
    with _exclusive_lock(os.path.join(W.STATE_DIR, W.CYCLE_LOCK.format(key=A.project_key(world.root))), timeout=0):
        code, row = _run(world.cfg, capsys, prompt=JOB, acceptance=BOUND)
    assert (code, row["outcome"]) == (3, "not-now") and _turns(world) == []


def test_a_turn_left_running_is_the_watchdogs_to_know(world, capsys):
    world.turn = _Working
    code, row = _run(world.cfg, capsys, prompt=JOB, slice="S1", acceptance=BOUND, wait=0.0)
    assert (code, row["outcome"], row["turn"]["exit"]) == (0, "running", None)

    world.process(4242, ["/agents/kiro-cli", "chat"])
    code, row = _run(world.cfg, capsys, slice="S1")
    assert code == 3 and "already in this tree" in row["reason"]
    world.cycle(dry_run=False)
    assert len(_turns(world)) == 1


def test_a_run_right_after_a_run_does_not_wait_out_the_idle_window(world, capsys):
    assert _run(world.cfg, capsys, prompt=JOB, slice="S1", acceptance=BOUND)[0] == 0
    world.transcript_age(1)                                  # its last words are seconds old, and nothing says it ended
    assert _run(world.cfg, capsys, slice="S1")[0] == 0


def test_the_nudge_switch_is_the_watchdogs_and_not_a_runs(world, capsys):
    _store(world.root, dict(world.cfg, features={"nudge": False}))
    assert _run(A.load_config(world.root), capsys, prompt=JOB, acceptance=BOUND)[0] == 0 and len(_turns(world)) == 1


def test_a_dry_run_changes_nothing(world, capsys):
    before = _board(world.root)
    code, row = _run(world.cfg, capsys, prompt=JOB, slice="S1", acceptance=BOUND, dry_run=True)
    assert (code, row["outcome"], row["state"]) == (0, "would-start", None) and "admits S1" in row["reason"]
    assert _turns(world) == [] and _board(world.root) == before and not os.path.exists(W.state_path(world.root))


# ---- a first session ------------------------------------------------------------------------------------------------

def test_no_first_turn_is_granted_more_than_the_turns_after_it():
    for ident, adapter in sorted(A.package_adapters().items()):
        argv = A.first_turn_argv(adapter)
        resumed = A.role_commands(adapter).get("implementer")
        if not argv or not resumed:
            continue
        argv = A.admit_rewrites(argv)[0]
        argv = A.pinned_argv(argv + A.unattended_flags(adapter, argv)[0], "implementer", adapter)[0]
        own = {(why, command) for why, command, _ in AL.problems(resumed, {}, "implementer")}
        assert {(why, command) for why, command, _ in AL.problems(argv, {}, "implementer")} <= own, ident
        assert set(A.bypass_arguments(argv)) <= set(A.bypass_arguments(resumed)), ident


def test_an_implementer_with_no_session_yet_starts_one_and_a_nudge_does_not(world, monkeypatch, capsys):
    cfg = dict(world.cfg, implementer={"adapter": "claude-code", "session": "auto", "name": "claude"})
    _store(world.root, cfg)
    cfg = A.load_config(world.root)
    monkeypatch.setattr(A, "session_paths", lambda cfg: (None, None))
    code, row = _run(cfg, capsys, prompt=JOB, acceptance=BOUND)
    turn, = _turns(world)
    assert code == 0 and row["turn"]["session"] == "new"
    assert turn[:2] == ["/agents/claude", "-p"] and "--resume" not in turn
    assert "--allowedTools" in turn and "--dangerously-skip-permissions" not in turn
    assert W.implementer_turn(world.root, cfg, "x")[1][0] == "session"


def test_a_session_nobody_can_place_is_not_passed_over(world, monkeypatch, capsys):
    cfg = dict(world.cfg, implementer={"adapter": "claude-code", "session": "auto", "name": "claude",
                                       "_session": {"how": "ambiguous", "why": "2 sessions", "trusted": False, "count": 2}})
    monkeypatch.setattr(W, "turn_hold", lambda root, cfg, role: None)
    code, row = _run(cfg, capsys, prompt=JOB, acceptance=BOUND)
    assert code == 2 and "2 sessions" in row["reason"] and _turns(world) == []


def test_the_session_a_run_made_is_settled_as_the_implementers(world, monkeypatch):
    cfg = dict(world.cfg, implementer={"adapter": "claude-code", "session": "auto", "name": "claude"})
    rows = [{"session": "theirs", "workspace_hash": None}]
    monkeypatch.setattr(A, "_role_rows", lambda role, ident, cwd: list(rows))
    known = A.role_session_ids(cfg, "implementer")
    assert not A.settle_started_session(cfg, "implementer", known)
    rows.append({"session": "ours", "workspace_hash": None})
    assert A.settle_started_session(cfg, "implementer", known)
    assert A.session_records(world.root)["implementer"]["session"] == "ours"
    rows.append({"session": "another", "workspace_hash": None})
    assert not A.settle_started_session(cfg, "implementer", known)


# ---- the DeepSeek Harness -------------------------------------------------------------------------------------------

def test_the_deepseek_adapter_runs_the_program_deepseek_ships(world, monkeypatch, capsys):
    """Its flags are the ones docs/cli-help.md of deepseek-ai/deepseek-harness lists for `dsh headless`; no turn of it
    was run, so the adapter stays untested, and it reviews nothing."""
    adapter = A.package_adapters()["deepseek"]
    assert adapter["verified"] == "untested" and not A.reviewer_eligibility(adapter)[0]
    grant = ["--permission-mode=workspace-write", "--approval-policy=never"]
    assert A.role_commands(adapter)["implementer"] \
        == ["dsh", "headless", "--session-id", "{session}", "{prompt}"] + grant
    assert A._headless_argv(["dsh", "headless", "x"]) and not A._headless_argv(["dsh", "web"])

    which = W.shutil.which
    monkeypatch.setattr(W.shutil, "which", lambda name, path=None, mode=None: "/agents/dsh"
                        if os.path.basename(name) == "dsh" else which(name, path, mode))
    monkeypatch.setattr(A, "session_paths", lambda cfg: (None, None))
    cfg = dict(world.cfg, implementer={"adapter": "deepseek", "name": "dsh"})
    _store(world.root, cfg)
    code, row = _run(A.load_config(world.root), capsys, prompt=JOB, slice="S1", acceptance=BOUND)
    turn, = _turns(world)
    assert code == 0 and row["turn"]["session"] == "new"
    assert turn == ["/agents/dsh", "headless", "-"] + grant        # the job is on standard input, not in the process list


# ---- what the second reading found ----------------------------------------------------------------------------------

def test_a_board_without_the_heading_is_an_answer_and_not_a_traceback(world, capsys):
    path = os.path.join(world.root, ".polyctl", "board.md")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("# board\n\n## running\n\n## blocked\n\n## done\n")
    code, row = _run(world.cfg, capsys, prompt=JOB, slice="S1", acceptance=BOUND)
    assert code == 2 and "no ## queued heading" in row["reason"] and row["turn"] is None
    assert _turns(world) == []


def test_an_interrupt_before_the_turn_says_nothing_of_a_turn(world, monkeypatch, capsys):
    def interrupted(*_):
        raise KeyboardInterrupt
    monkeypatch.setattr(A, "rotate_if_exhausted", interrupted)
    with pytest.raises(KeyboardInterrupt):
        cli.cmd_run(world.cfg, _args(prompt=JOB, slice="S1", acceptance=BOUND))
    assert "the turn goes on" not in capsys.readouterr().out and _turns(world) == []


def test_a_turn_a_cycle_ended_leaves_the_turn_started_after_it_on_record(world, capsys):
    polled = []

    class Ended(_Exited):
        def poll(self):
            polled.append(1)
            if len(polled) <= 12:                             # the first seconds, waited out where it starts
                return None
            if len(polled) == 13:
                W.save_state(world.root, dict(W.load_state(world.root), child_pid=5151))
            return -9
    world.turn = Ended
    code, row = _run(world.cfg, capsys, prompt=JOB, slice="S1", acceptance=BOUND)
    assert code == 1 and row["turn"]["exit"] == -9
    assert W.load_state(world.root)["child_pid"] == 5151


def test_the_turn_is_for_the_slice_it_is_told_of_whatever_runs_after_the_rotation(world, monkeypatch, capsys):
    world.board("running", "- [S1] a slice · acceptance: x")

    def rotate(cfg, argv, role):
        path = os.path.join(world.root, ".polyctl", "board.md")
        text = _board(world.root).replace("- [S1] a slice", "- [S2] another slice")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return {"ok": True}
    monkeypatch.setattr(A, "rotate_if_exhausted", rotate)
    code, row = _run(world.cfg, capsys, prompt=JOB)
    assert code == 2 and row["slice"] == "S1" and "S1 is not on the board" in row["reason"]
    assert _turns(world) == []


def test_a_slice_done_during_the_rotation_is_already_done(world, monkeypatch, capsys):
    world.board("queued", "- [S1] a slice · acceptance: x")

    def rotate(cfg, argv, role):
        path = os.path.join(world.root, ".polyctl", "board.md")
        text = _board(world.root).replace("- [S1] a slice · acceptance: x\n", "")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text.replace("## done\n", "## done\n- [S1] a slice · acceptance: x\n", 1))
        return {"ok": True}
    monkeypatch.setattr(A, "rotate_if_exhausted", rotate)
    code, row = _run(world.cfg, capsys, prompt=JOB, slice="S1")
    assert (code, row["outcome"], row["turn"]) == (0, "already-done", None) and _turns(world) == []


@pytest.mark.parametrize("write", [1, 2])
def test_a_turn_whose_record_cannot_be_written_is_still_named(world, monkeypatch, capsys, write):
    """The disk is full once the turn runs: the caller learns that one does, and which."""
    world.turn, saved = _Working, []

    def full(root, st):
        saved.append(1)
        if len(saved) == write:
            raise OSError(28, "No space left on device")
    monkeypatch.setattr(W, "save_state", full)
    code, row = _run(world.cfg, capsys, prompt=JOB, slice="S1", acceptance=BOUND, wait=0.0)
    assert (code, row["outcome"], row["turn"]["pid"]) == (1, "failed", 4242)
    assert "No space left" in row["reason"] and len(_turns(world)) == 1
