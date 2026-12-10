import errno
import json
import os

import pytest

from polyctl import lib as A
from polyctl import procs
from polyctl import watchdog as W

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX signal-0 probes only")


def test_pid_alive_eperm_returns_true_unless_zombie(monkeypatch):
    def raise_eperm(pid, sig):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "kill", raise_eperm)
    monkeypatch.setattr(procs, "zombie", lambda pid: False)
    assert A._pid_alive(424242) is True

    monkeypatch.setattr(procs, "zombie", lambda pid: True)
    assert A._pid_alive(424242) is False


def test_pid_alive_esrch_returns_false(monkeypatch):
    def raise_esrch(pid, sig):
        raise ProcessLookupError(errno.ESRCH, "No such process")

    def fail_if_called(pid):
        raise AssertionError("zombie check must not run on ESRCH")

    monkeypatch.setattr(os, "kill", raise_esrch)
    monkeypatch.setattr(procs, "zombie", fail_if_called)
    assert A._pid_alive(424242) is False


def test_command_state_killpg_eperm_returns_unknown(monkeypatch):
    def raise_esrch(pid, sig):
        raise ProcessLookupError(errno.ESRCH, "No such process")

    def raise_eperm(pgid, sig):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "kill", raise_esrch)
    monkeypatch.setattr(os, "killpg", raise_eperm)
    assert A._command_state({"pid": 424242, "start": "t0"}) == "unknown"


def test_command_state_killpg_esrch_returns_gone(monkeypatch):
    def raise_esrch(pid, sig):
        raise ProcessLookupError(errno.ESRCH, "No such process")

    monkeypatch.setattr(os, "kill", raise_esrch)
    monkeypatch.setattr(os, "killpg", raise_esrch)
    assert A._command_state({"pid": 424242, "start": "t0"}) == "gone"


def test_helper_register_keeps_unreadable_start_on_eperm(monkeypatch, tmp_path):
    monkeypatch.setattr(A, "HOME", str(tmp_path))
    monkeypatch.setattr(procs, "zombie", lambda pid: False)
    root = str(tmp_path / "repo")
    starts = {5001: "start-5001", 5002: "start-5002"}
    monkeypatch.setattr(A, "_process_start", lambda pid, refresh=False: starts.get(pid))

    A.helper_register(root, 5001, "reviewer")
    starts[5001] = None

    def raise_eperm(pid, sig):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "kill", raise_eperm)
    A.helper_register(root, 5002, "architect")

    with open(A.helpers_path(root), encoding="utf-8") as fh:
        data = json.load(fh)
    assert "5001" in data
    assert data["5001"]["start"] == "start-5001"
    assert "5002" in data


def test_helper_register_drops_unreadable_start_on_esrch(monkeypatch, tmp_path):
    monkeypatch.setattr(A, "HOME", str(tmp_path))
    monkeypatch.setattr(procs, "zombie", lambda pid: False)
    root = str(tmp_path / "repo")
    starts = {5001: "start-5001", 5002: "start-5002"}
    monkeypatch.setattr(A, "_process_start", lambda pid, refresh=False: starts.get(pid))

    A.helper_register(root, 5001, "reviewer")
    starts[5001] = None

    def raise_esrch(pid, sig):
        raise ProcessLookupError(errno.ESRCH, "No such process")

    monkeypatch.setattr(os, "kill", raise_esrch)
    A.helper_register(root, 5002, "architect")

    with open(A.helpers_path(root), encoding="utf-8") as fh:
        data = json.load(fh)
    assert "5001" not in data
    assert "5002" in data


def test_helper_register_drops_reused_pid_when_start_differs(monkeypatch, tmp_path):
    monkeypatch.setattr(A, "HOME", str(tmp_path))
    root = str(tmp_path / "repo")
    starts = {5001: "start-5001", 5002: "start-5002"}
    monkeypatch.setattr(A, "_process_start", lambda pid, refresh=False: starts.get(pid))

    A.helper_register(root, 5001, "reviewer")
    starts[5001] = "start-reused"
    A.helper_register(root, 5002, "architect")

    with open(A.helpers_path(root), encoding="utf-8") as fh:
        data = json.load(fh)
    assert "5001" not in data
    assert "5002" in data


def test_watchdog_pid_exists_eperm_returns_true(monkeypatch):
    def raise_eperm(pid, sig):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "kill", raise_eperm)
    assert W._pid_exists(424242) is True


def test_watchdog_pid_exists_esrch_returns_false(monkeypatch):
    def raise_esrch(pid, sig):
        raise ProcessLookupError(errno.ESRCH, "No such process")

    monkeypatch.setattr(os, "kill", raise_esrch)
    assert W._pid_exists(424242) is False
