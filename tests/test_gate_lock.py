"""The machine gate lock is waited for whoever holds it, except by the run it is held for (GATE-LOCK-SAME-ROOT).

`polyctl verify` and `polyctl merge-check` waited for the lock only when another project held it. Held for
their own project - an implementer's `polyctl lock -- <suite>` beside the architect's `polyctl verify` in one
checkout - they tried to take it, ignored that the take failed and ran a second suite anyway; and two
runs that looked at a free lock at the same moment both went on the same way
(docs/audit/2026-09-08-adversarial.md). Now the lock is taken before it is looked at, and a holder is
waited for whichever project it runs for. The one holder a run goes ahead under is its own: this
process, already holding it, or a process that started this one, as `polyctl lock -- polyctl verify` does.
"""
import json
import os
import shlex
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from polyctl import cli, lib as A
from tests.conftest import CALM_POLYCTL


def _git(root, *args):
    return subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=root, check=True,
                          capture_output=True, text=True).stdout.strip()


def _gates(root):
    """One gate that passes, in a quick and a full profile."""
    argv = [sys.executable, "-c", "print('gate ok')"]
    command = subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)
    spec = {"gates": {"smoke": {"run": command, "expect": "exit_zero", "timeout": 60}},
            "profiles": {"quick": ["smoke"], "full": ["smoke"]}, "default_profile": "quick"}
    with open(os.path.join(root, ".polyctl", "gates.json"), "w", encoding="utf-8") as fh:
        json.dump(spec, fh)


def _held(lock, root, pid):
    """The lock as a run for `root` in process `pid` writes it."""
    lock.write_text(json.dumps({"root": root, "pid": pid, "at": int(time.time())}), encoding="utf-8")


class _Clock:
    """lib's time module, except that sleeping moves this clock on instead of waiting."""

    def __init__(self):
        self.now, self.slept = time.time(), 0

    def __getattr__(self, name):
        return getattr(time, name)

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.slept += seconds
        self.now += seconds


@pytest.fixture
def lock(tmp_path, monkeypatch):
    """The machine gate lock, in this test's directory instead of the machine's."""
    path = tmp_path / "gate.lock"
    monkeypatch.setattr(A, "GATE_LOCK", str(path))
    return path


@pytest.fixture
def clock(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(A, "time", clock)
    return clock


@pytest.fixture
def other_process():
    """A live process that is neither this one nor one that started it, so a lock it holds is someone else's."""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    yield child.pid
    child.kill()
    child.wait()


def test_verify_waits_for_a_run_in_its_own_project_and_refuses_when_it_does_not_end(project, lock, clock,
                                                                                    other_process, capsys):
    root = project["root"]
    _gates(root)
    _held(lock, root, other_process)                 # a `polyctl lock -- <suite>` in this checkout, say

    assert cli.cmd_verify(project, SimpleNamespace(profile="quick", wait=60)) == 2

    out = capsys.readouterr().out
    assert clock.slept >= 60                         # the whole --wait, then the refusal
    assert "another run in this project holds the machine lock" in out and f"pid {other_process}" in out
    assert "still busy; not starting a second suite" in out
    assert A.latest_verification(root) is None       # no gate ran, so nothing was recorded
    assert json.loads(lock.read_text(encoding="utf-8"))["pid"] == other_process


def test_verify_still_waits_for_another_project_and_refuses_as_it_did(project, lock, clock, other_process,
                                                                      tmp_path, capsys):
    root = project["root"]
    _gates(root)
    _held(lock, str(tmp_path / "other-project"), other_process)

    assert cli.cmd_verify(project, SimpleNamespace(profile="quick", wait=60)) == 2

    out = capsys.readouterr().out
    assert clock.slept >= 60
    assert "other-project is running its gates" in out and "still busy; not starting a second suite" in out
    assert A.latest_verification(root) is None
    assert json.loads(lock.read_text(encoding="utf-8"))["pid"] == other_process


def test_a_lock_taken_between_the_look_and_the_take_is_waited_for(project, lock, clock, other_process, tmp_path,
                                                                   monkeypatch, capsys):
    """The race the audit found: two runs look, both find the lock free, one takes it, and the other ran anyway."""
    root = project["root"]
    _gates(root)
    _held(lock, str(tmp_path / "other-project"), other_process)
    real, looks = A.gate_lock_holder, []

    def free_at_the_first_look():
        looks.append(True)
        return None if len(looks) == 1 else real()

    monkeypatch.setattr(A, "gate_lock_holder", free_at_the_first_look)

    assert cli.cmd_verify(project, SimpleNamespace(profile="quick", wait=60)) == 2

    assert clock.slept >= 60 and "still busy; not starting a second suite" in capsys.readouterr().out
    assert A.latest_verification(root) is None


def test_merge_check_waits_for_a_run_in_its_own_project_and_refuses_when_it_does_not_end(project, lock, clock,
                                                                                        other_process, capsys):
    root = project["root"]
    _gates(root)
    base = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    _git(root, "checkout", "-q", "-b", "feature")
    with open(os.path.join(root, "feature.txt"), "w", encoding="utf-8") as fh:
        fh.write("feature\n")
    _git(root, "add", "feature.txt", ".polyctl/gates.json")
    _git(root, "commit", "-q", "-m", "feature")
    _git(root, "checkout", "-q", base)
    _held(lock, root, other_process)

    assert cli.cmd_merge_check(project, SimpleNamespace(branch="feature", into="HEAD", profile="full", wait=60)) == 2

    out = capsys.readouterr().out
    assert clock.slept >= 60 and "another run in this project holds the machine lock" in out
    assert A.merge_checks(root) == []                # no gate ran on the merge, so nothing was recorded
    assert len(_git(root, "worktree", "list").splitlines()) == 1


def test_a_verify_inside_a_hold_this_process_already_has_runs_and_leaves_the_lock_held(project, lock):
    root = project["root"]
    _gates(root)
    assert A.acquire_gate_lock(root, 0)
    try:
        assert cli.cmd_verify(project, SimpleNamespace(profile="quick", wait=0)) == 0
        assert A.latest_verification(root)["passed"] is True
        assert A.gate_lock_holder()["pid"] == os.getpid()    # it let go of nothing it had not taken
    finally:
        A.release_gate_lock()
    assert not lock.exists()


def test_a_verify_started_under_polyctl_lock_runs_inside_the_lock_its_parent_holds(project):
    root = project["root"]
    _gates(root)
    # Both processes find their home, and the machine lock in it, in this test's directory.
    env = A.self_child_env(dict(os.environ, HOME=A.HOME, USERPROFILE=A.HOME))
    polyctl = [sys.executable, "-m", "polyctl", "-C", root]
    # `polyctl lock` reads the machine, calm as every test's (MACHINE-PRESSURE); the verify under its lock reads none.
    held = CALM_POLYCTL + ["-C", root, "lock", "--wait", "0", "--"]

    done = subprocess.run(held + polyctl + ["verify", "--wait", "0"], cwd=root, env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)

    assert done.returncode == 0, done.stdout + done.stderr
    assert "waiting up to" not in done.stdout        # it did not wait for the lock its own parent holds
    assert A.latest_verification(root)["passed"] is True
    assert not os.path.exists(os.path.join(A.HOME, ".polyctl", "gate.lock"))    # `polyctl lock` let it go at the end


def test_only_this_process_and_those_that_started_it_count_as_the_run_a_lock_is_held_for(other_process):
    assert A.self_or_ancestor(os.getpid())
    if os.getppid() > 1:
        assert A.self_or_ancestor(os.getppid())
    assert not A.self_or_ancestor(other_process)     # a process this one started did not start this one
    assert not A.self_or_ancestor(1)                 # every process descends from it, so it never counts
    assert not A.self_or_ancestor(None) and not A.self_or_ancestor("not a pid")


# ---- VERIFY-LOCK-LATE ---------------------------------------------------------------------------

def test_a_verify_with_no_gates_declared_says_so_without_waiting_for_the_lock(project, lock, clock,
                                                                            other_process, capsys):
    root = project["root"]
    _held(lock, root, other_process)                 # another suite holds the machine

    assert cli.cmd_verify(project, SimpleNamespace(profile=None, wait=60)) == 1

    out = capsys.readouterr().out
    assert "No .polyctl/gates.json" in out and "waiting up to" not in out
    assert clock.slept == 0                          # told at once, not after the wait
    assert json.loads(lock.read_text(encoding="utf-8"))["pid"] == other_process


def test_a_verify_of_a_profile_the_project_lacks_says_so_without_waiting_for_the_lock(project, lock, clock,
                                                                                     other_process, capsys):
    root = project["root"]
    _gates(root)
    _held(lock, root, other_process)

    assert cli.cmd_verify(project, SimpleNamespace(profile="nightly", wait=60)) == 1

    out = capsys.readouterr().out
    assert "unknown profile nightly; have: quick, full" in out and "waiting up to" not in out
    assert clock.slept == 0
    assert A.latest_verification(root) is None


def test_a_verify_with_gates_to_run_still_waits_for_the_lock(project, lock, clock, other_process, capsys):
    root = project["root"]
    _gates(root)
    _held(lock, root, other_process)

    assert cli.cmd_verify(project, SimpleNamespace(profile="quick", wait=30)) == 2

    assert clock.slept >= 30 and "still busy; not starting a second suite" in capsys.readouterr().out


# ---- ANCESTOR-WINDOWS ---------------------------------------------------------------------------

def test_the_platform_names_the_process_that_started_this_one():
    from polyctl import procs
    assert procs.ppid(os.getpid()) == os.getppid()
    assert A.ancestry(os.getpid()) == (True, None)
    assert A.ancestry("not a pid") == (False, None)


@pytest.mark.skipif(os.name != "nt", reason="Toolhelp is Windows' process list")
def test_windows_reads_a_parent_from_toolhelp_without_powershell():
    from polyctl import procs
    assert procs._backend().ppid(os.getpid()) == os.getppid()


def test_a_parent_the_platform_does_not_give_is_said_before_the_holder_is_waited_for(
        project, lock, clock, other_process, capsys, monkeypatch):
    from polyctl import procs
    root = project["root"]
    _gates(root)
    _held(lock, root, other_process)
    monkeypatch.setattr(procs, "ppid", lambda pid: None)       # as where PowerShell answered nothing

    assert cli.cmd_verify(project, SimpleNamespace(profile="quick", wait=30)) == 2

    out = capsys.readouterr().out
    assert f"cannot tell whether pid {other_process} started this run" in out
    assert f"this platform did not say which process started pid {os.getppid()}" in out
    assert clock.slept >= 30 and "still busy; not starting a second suite" in out


def _two_gates(root, first, second):
    """A quick profile of two gates whose `serialise` keys are given (None leaves the key out)."""
    argv = [sys.executable, "-c", "print('gate ok')"]
    command = subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)
    gates = {}
    for name, value in (("one", first), ("two", second)):
        gates[name] = {"run": command, "expect": "exit_zero", "timeout": 60}
        if value is not None:
            gates[name]["serialise"] = value
    spec = {"gates": gates, "profiles": {"quick": ["one", "two"]}, "default_profile": "quick"}
    with open(os.path.join(root, ".polyctl", "gates.json"), "w", encoding="utf-8") as fh:
        json.dump(spec, fh)


def test_verify_of_light_gates_runs_beside_a_suite_and_records_that_it_held_no_lock(project, lock, clock,
                                                                                    other_process, tmp_path, capsys):
    root = project["root"]
    _two_gates(root, False, False)
    _held(lock, str(tmp_path / "other-project"), other_process)

    assert cli.cmd_verify(project, SimpleNamespace(profile="quick", wait=60)) == 0

    assert "waiting up to" not in capsys.readouterr().out and clock.slept == 0
    assert A.latest_verification(root)["machine_lock"] is False
    assert json.loads(lock.read_text(encoding="utf-8"))["pid"] == other_process


def test_verify_with_one_gate_without_the_key_still_waits_for_the_lock(project, lock, clock, other_process, tmp_path,
                                                                       capsys):
    root = project["root"]
    _two_gates(root, False, None)
    _held(lock, str(tmp_path / "other-project"), other_process)

    assert cli.cmd_verify(project, SimpleNamespace(profile="quick", wait=60)) == 2

    assert "waiting up to" in capsys.readouterr().out and clock.slept >= 60
    assert A.latest_verification(root) is None


def test_verify_takes_the_lock_and_records_it_for_a_serialised_gate(project, lock):
    root = project["root"]
    _two_gates(root, False, True)

    assert cli.cmd_verify(project, SimpleNamespace(profile="quick", wait=0)) == 0

    assert A.latest_verification(root)["machine_lock"] is True


def test_a_serialise_that_is_not_true_or_false_stops_verify_before_anything_runs(project, lock, capsys):
    root = project["root"]
    _two_gates(root, "no", False)

    assert cli.cmd_verify(project, SimpleNamespace(profile="quick", wait=0)) == 2

    out = capsys.readouterr().out
    assert "no usable .polyctl/gates.json" in out and "serialise is not true or false" in out
    assert A.latest_verification(root) is None
