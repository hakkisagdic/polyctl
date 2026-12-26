"""An alarm nobody saw is not called sent (NOTIFY-UNSEEN).

`watchdog.notify` did not look at what its channels answered. With keyflip's notification permission off and neither
Telegram nor ntfy set up, `polyctl notices` said "sent", and the same alarm then stayed quiet for its whole window.
"""
import pytest

from polyctl import lib as A, ntfy, telegram
from polyctl import watchdog as W

HOUR = 3600
QUIET = {"desktop": False, "telegram": 0, "ntfy": False}


@pytest.fixture
def channels(monkeypatch):
    """What each channel answers; an exception is raised. `rung` holds the calls."""
    answers, rung = dict(QUIET), []

    def channel(name):
        def send(*args, **kw):
            rung.append(name)
            if isinstance(answers[name], Exception):
                raise answers[name]
            return answers[name]
        return send
    monkeypatch.setattr(W, "desktop_notify", channel("desktop"))
    monkeypatch.setattr(telegram, "send", channel("telegram"))
    monkeypatch.setattr(ntfy, "send", channel("ntfy"))
    answers["rung"] = rung
    return answers


def _notify(root, **kw):
    return W.notify("proj: cap hit", "daily cap reached", root, key="cap", window=HOUR, audience="human", **kw)


def _rows(root, key="cap"):
    return [n for n in A.notices(root, limit=50, include_suppressed=True) if n.get("key") == key]


def test_an_alarm_no_channel_showed_is_recorded_unsent_and_rings_again(project, channels):
    root = project["root"]
    assert _notify(root) is False
    [row] = _rows(root)
    assert row["sent"] is False and row["msg"] == "daily cap reached [no channel showed it]"
    assert not A.notice_recently_sent(root, "cap", HOUR)

    channels["desktop"] = True                  # the permission is back
    assert _notify(root) is True
    assert [r["sent"] for r in _rows(root)].count(True) == 1
    assert channels["rung"].count("desktop") == 2

    assert _notify(root) is False               # shown now, so the window holds
    assert channels["rung"].count("desktop") == 2


@pytest.mark.parametrize("name, answer", [("desktop", True), ("telegram", 2), ("ntfy", True)])
def test_one_channel_that_took_it_is_enough_and_every_channel_is_asked(project, channels, name, answer):
    for other in QUIET:
        channels[other] = answer if other == name else (RuntimeError("down") if other != "desktop" else False)
    assert _notify(project["root"]) is True
    assert channels["rung"] == ["desktop", "telegram", "ntfy"]
    assert [r["sent"] for r in _rows(project["root"])] == [True]


def test_a_condition_that_was_not_shown_has_not_rung(project, channels):
    """With `what`, an alarm rings once for what it says; one nobody saw has not said it yet."""
    root = project["root"]
    assert _notify(root, what="cap 40") is False
    channels["ntfy"] = True
    assert _notify(root, what="cap 40") is True
    assert _notify(root, what="cap 40") is False


def test_alarms_test_says_that_nothing_showed_it(project, channels, capsys):
    from types import SimpleNamespace
    from polyctl import cli
    args = SimpleNamespace(action="test", level="orange", key=None)
    assert cli.cmd_alarms(project, args) == 0
    assert "suppressed" in capsys.readouterr().out
