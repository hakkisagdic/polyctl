"""Unrecognised SMTP tls values and unencrypted remote logins fail closed (FAB-1003)."""
import json

import pytest

from polyctl import email


@pytest.fixture
def conf(tmp_path, monkeypatch):
    path = tmp_path / "email.json"
    monkeypatch.setattr(email, "CONF", str(path))
    monkeypatch.setattr(email, "_TLS_NOTICE_SEEN", set(), raising=False)
    _Server.calls = []
    return path


class _Server:
    calls = []

    def __init__(self, host, port, timeout=0, context=None):
        _Server.calls.append(("connect", host, port))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        _Server.calls.append(("starttls",))

    def login(self, user, password):
        _Server.calls.append(("login", user, password))

    def send_message(self, message):
        _Server.calls.append(("send",))


def _write_smtp(conf, **overrides):
    cfg = {
        "provider": "smtp",
        "host": "smtp.example.test",
        "user": "me@example.test",
        "password": "pw",
        "to": "me@example.test",
    }
    cfg.update(overrides)
    conf.write_text(json.dumps(cfg), encoding="utf-8")


def test_smtp_tls_case_insensitive_starttls_upgrades_before_login(conf):
    _write_smtp(conf, tls="STARTTLS")

    assert email.send("red", "body", root=None, opener=_Server) is True
    assert _Server.calls == [
        ("connect", "smtp.example.test", 587),
        ("starttls",),
        ("login", "me@example.test", "pw"),
        ("send",),
    ]

    _Server.calls = []
    _write_smtp(conf, tls="  IMPLICIT  ")

    assert email.send("red", "body", root=None, opener=_Server) is True
    assert _Server.calls == [
        ("connect", "smtp.example.test", 465),
        ("login", "me@example.test", "pw"),
        ("send",),
    ]


@pytest.mark.parametrize("bad_tls", ("ssl", 5, False, 0, [], "   "))
def test_smtp_unrecognised_tls_fails_closed_without_connecting(conf, bad_tls):
    _write_smtp(conf, tls=bad_tls)

    cfg = email.config()
    assert cfg is not None
    assert email.send("red", "body", root=None, opener=_Server) is False
    assert email.Smtp().send(cfg, "red", "body", "polyctl", opener=_Server) is False
    assert _Server.calls == []


def test_smtp_unrecognised_tls_records_notice_once_without_password(conf, tmp_path):
    _write_smtp(conf, tls="ssl", password="pw-test")

    assert email.send("red", "body", root=tmp_path, opener=_Server) is False
    assert email.send("red", "body", root=tmp_path, opener=_Server) is False
    assert _Server.calls == []

    notices_path = tmp_path / ".polyctl" / "ledger" / "notices.jsonl"
    raw = notices_path.read_text(encoding="utf-8")
    assert "pw-test" not in raw
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    tls_rows = [row for row in rows if row.get("title") == "mail: tls value not recognised"]
    assert len(tls_rows) == 1
    assert tls_rows[0]["sent"] is False


@pytest.mark.parametrize("tls", ("none", "NONE"))
def test_smtp_tls_none_refuses_login_on_non_loopback_host(conf, tls):
    _write_smtp(conf, tls=tls)

    assert email.send("red", "body", root=None, opener=_Server) is False
    assert _Server.calls == []


def test_smtp_tls_none_without_user_sends(conf):
    _write_smtp(conf, host="relay.example.test", port=25, user=None, password=None, tls="none")

    assert email.send("red", "body", root=None, opener=_Server) is True
    assert _Server.calls == [
        ("connect", "relay.example.test", 25),
        ("send",),
    ]


@pytest.mark.parametrize("host", ("127.0.0.1", "localhost", "::1"))
def test_smtp_tls_none_with_user_on_loopback_sends(conf, host):
    _write_smtp(conf, host=host, port=1025, tls="none")

    assert email.send("red", "body", root=None, opener=_Server) is True
    assert _Server.calls == [
        ("connect", host, 1025),
        ("login", "me@example.test", "pw"),
        ("send",),
    ]
