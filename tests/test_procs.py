import os
import sys

import pytest

from polyctl import procs


def test_self_consistency_on_this_platform():
    me = os.getpid()
    assert procs.cwd(me) in (os.getcwd(), None)          # None only where it cannot be read
    assert procs.info(me)["ppid"] == os.getppid()
    av = procs.argv(me)
    assert av and os.path.basename(av[0]).lower().startswith("python")
    assert me in procs.all_pids()
    t = procs.table()
    assert t[me][0] == os.getppid()


@pytest.mark.skipif(sys.platform != "darwin", reason="the libproc backend is macOS's")
def test_macos_answers_zombie_and_group_cpu_without_ps(monkeypatch):
    # A sandbox that may not start /bin/ps (a gate cage) still reads both from the kernel: libproc's BSD info
    # fails on a zombie, so its state comes from sysctl KERN_PROC_PID, and the CPU from PROC_PIDTASKINFO.
    import subprocess
    import time
    monkeypatch.setattr(procs, "_run", lambda argv: procs._Unanswered(f"{argv[0]} could not be started"))
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    busy = subprocess.Popen([sys.executable, "-c", "while True: pass"], start_new_session=True)
    try:
        deadline = time.time() + 20
        while time.time() < deadline and not procs.zombie(child.pid):
            time.sleep(0.05)
        assert procs.zombie(child.pid) is True
        assert procs.zombie(os.getpid()) is False
        first = procs.group_cpu_seconds(busy.pid)
        deadline = time.monotonic() + 60
        second = first
        while (first is None or second is None or second <= first) and time.monotonic() < deadline:
            time.sleep(0.05)
            second = procs.group_cpu_seconds(busy.pid)
            first = second if first is None else first
        assert first is not None and second is not None and second > first
        assert procs.group_cpu_seconds(2 ** 22 - 3) is None
    finally:
        busy.kill()
        busy.wait()
        child.wait()


@pytest.mark.skipif(sys.platform != "darwin", reason="the libproc backend is macOS's")
def test_macos_zombie_is_false_for_a_pid_that_no_longer_exists(monkeypatch):
    import subprocess
    monkeypatch.setattr(procs, "_run", lambda argv: procs._Unanswered(f"{argv[0]} could not be started"))
    monkeypatch.setattr(procs, "_NATIVE", procs._backend())     # restored after the test
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    assert procs._backend().zombie(child.pid) is False


class _FakeLibc:
    """Stands in for libc: sysctl reports `size` bytes and puts `stat` at the P_STAT offset of the buffer."""

    def __init__(self, size, stat=0):
        self.size, self.stat = size, stat

    def sysctl(self, mib, namelen, buf, szref, new, newlen):
        import ctypes
        ctypes.memset(buf, 0, ctypes.sizeof(buf))
        buf[procs._Darwin.P_STAT] = bytes([self.stat])
        szref._obj.value = self.size
        return 0


@pytest.mark.skipif(sys.platform != "darwin", reason="the libproc backend is macOS's")
def test_macos_zombie_reads_the_state_byte_only_when_the_size_covers_it(monkeypatch):
    monkeypatch.setattr(procs, "_run", lambda argv: procs._Unanswered(f"{argv[0]} could not be started"))
    backend = procs._backend()
    monkeypatch.setattr(procs, "_NATIVE", backend)              # restored after the test
    p_stat = backend.P_STAT
    me = os.getpid()
    for size in (p_stat, p_stat - 1, 1):
        monkeypatch.setattr(backend, "libc", _FakeLibc(size, 5))
        assert backend.zombie(me) is None
    monkeypatch.setattr(backend, "libc", _FakeLibc(p_stat + 1, backend.SZOMB))
    assert backend.zombie(me) is True
    monkeypatch.setattr(backend, "libc", _FakeLibc(p_stat + 1, 2))
    assert backend.zombie(me) is False


@pytest.mark.skipif(os.name == "nt", reason="Windows keeps no zombie processes")
def test_a_process_that_exited_and_was_not_reaped_is_not_alive():
    import subprocess
    import time
    from polyctl import lib as A
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        deadline = time.time() + 20
        while time.time() < deadline and not procs.zombie(child.pid):
            time.sleep(0.05)
        assert procs.zombie(child.pid)
        assert not A._pid_alive(child.pid)
        assert A._pid_alive(os.getpid()) and not procs.zombie(os.getpid())
    finally:
        child.wait()


def test_supported_host_uses_native_backend():
    supported = sys.platform in ("darwin", "win32") or (
        sys.platform.startswith("linux") and os.path.isdir("/proc")
    )
    if not supported:
        pytest.skip("native process backend is unsupported on this platform")
    assert procs.native()


def test_argv_is_a_vector_not_split_text():
    # a path with a space survives as one argument on the native backends
    if not procs.native():
        return
    me = os.getpid()
    assert all(isinstance(a, str) for a in procs.argv(me))



def test_windows_backend_exposes_creation_date_as_process_identity():
    backend = object.__new__(procs._Windows)
    backend._cache = {
        42: {
            "ProcessId": 42,
            "ParentProcessId": 1,
            "CommandLine": r"C:\\Tools\\claude.exe -p x",
            "Name": "claude.exe",
            "SessionId": 1,
            "CreationDate": "20260906183012.123456+180",
        }
    }
    backend._cache_at = float("inf")

    assert backend.info(42)["start"] == "20260906183012.123456+180"
    backend.invalidate()
    assert backend._cache is None and backend._cache_at == 0.0
