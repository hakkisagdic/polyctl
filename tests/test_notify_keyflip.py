"""On macOS a desktop alarm is keyflip's banner when keyflip is installed (NOTIFY-KEYFLIP)."""
import os
import re
import subprocess
from types import SimpleNamespace

import pytest

from polyctl import watchdog as W

KEYFLIP = os.path.join(os.sep, "opt", "homebrew", "bin", "keyflip")
OSASCRIPT = os.path.join(os.sep, "usr", "bin", "osascript")


@pytest.fixture
def mac(monkeypatch, real_desktop_notify):
    """A Mac with keyflip and osascript installed; `state.keyflip = None` takes keyflip away."""
    state = SimpleNamespace(calls=[], code=0, keyflip=KEYFLIP, error=None)
    monkeypatch.setattr(W.sys, "platform", "darwin")
    monkeypatch.setattr(W.A, "runnable_binary", lambda name: state.keyflip if name == "keyflip" else None)
    monkeypatch.setattr(W.A, "program_path", lambda name, path=None: OSASCRIPT if name == "osascript" else None)
    monkeypatch.setattr(W, "child_path", lambda: os.pathsep.join((os.path.join(os.sep, "node", "bin"), "/usr/bin")))

    def run(argv, **kwargs):
        state.calls.append((argv, kwargs))
        if state.error:
            raise state.error
        return SimpleNamespace(returncode=state.code)

    monkeypatch.setattr(W.subprocess, "run", run)
    return state


def _option(argv, name):
    return argv[argv.index(name) + 1]


def test_an_alarm_is_keyflips_banner_with_its_text_in_arguments_of_their_own(mac):
    title, body = 'proj: "quoted" $(boom)', "satır bir\nline two"

    assert W.desktop_notify(title, body) is True

    [(argv, kwargs)] = mac.calls
    assert argv[:3] == [KEYFLIP, "notify", "send"]
    assert _option(argv, "--title") == title and _option(argv, "--body") == body
    assert not kwargs.get("shell") and kwargs["timeout"] <= 30


def test_keyflip_finds_node_where_the_watchdog_was_started_with_a_minimal_path(mac, monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin")

    W.desktop_notify("proj: needs you", "a message")

    [(_, kwargs)] = mac.calls
    assert kwargs["env"]["PATH"].split(os.pathsep)[:2] == [os.path.dirname(KEYFLIP), os.path.join(os.sep, "node", "bin")]


def test_the_same_title_replaces_its_banner_and_every_group_is_one_keyflip_accepts(mac):
    titles = ["proj: needs you", "proj: needs you", "proje: seni bekliyor — ğüşiöç", "x" * 500, ""]
    for title in titles:
        W.desktop_notify(title, "a message")

    groups = [_option(argv, "--group") for argv, _ in mac.calls]
    # keyflip's own rule, src/notify.js GROUP_RE.
    assert all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", group) for group in groups)
    assert groups[0] == groups[1] and len(set(groups)) == 4


def test_an_empty_title_or_text_is_never_handed_to_keyflip_which_refuses_it(mac):
    W.desktop_notify("proj: cap hit", "  ")
    W.desktop_notify("", "a message")

    first, second = (argv for argv, _ in mac.calls)
    assert _option(first, "--body") == "proj: cap hit"
    assert _option(second, "--title") == "polyctl"


@pytest.mark.parametrize("code", [1, 2, 3, 4])
def test_a_banner_keyflip_could_not_show_is_reported_and_not_shown_as_script_editors(mac, code):
    mac.code = code

    assert W.desktop_notify("proj: needs you", "a message") is False
    assert [argv[0] for argv, _ in mac.calls] == [KEYFLIP]


@pytest.mark.parametrize("error", [OSError("gone"), ValueError("embedded null byte"),
                                   subprocess.TimeoutExpired("keyflip", 20)])
def test_a_keyflip_that_cannot_run_never_raises(mac, error):
    mac.error = error

    assert W.desktop_notify("proj: needs you", "a message") is False
    assert len(mac.calls) == 1


def test_without_keyflip_the_banner_is_osascripts_as_before(mac):
    mac.keyflip = None

    assert W.desktop_notify('proj: "needs" you', "a message") is True

    [(argv, _)] = mac.calls
    assert argv == [OSASCRIPT, "-e", "display notification \"a message\" with title \"proj: 'needs' you\""]


def test_no_other_platform_asks_keyflip_for_a_banner(mac, monkeypatch):
    monkeypatch.setattr(W.sys, "platform", "linux")

    assert W.desktop_notify("proj: needs you", "a message") is False
    assert mac.calls == []
