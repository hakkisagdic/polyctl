"""The findings of the hunt of 2026-11-20 that still held on 2026-12-25 (FAB-851)."""
import json
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from polyctl import cli, lib as A, mcp, settings as S, storage, telegram, watchdog as W
from tests.test_store_readings import add_session, make_store, tail_of


@pytest.fixture(autouse=True)
def _no_host_process_scan(monkeypatch):
    monkeypatch.setattr(A, "agent_pids", lambda *a, **k: [])


def _ledger(project, name):
    path = Path(project["root"], ".polyctl", "ledger", name)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def test_a_prune_keeps_what_was_written_while_it_read(project, monkeypatch):
    path = _ledger(project, "progress.jsonl")
    old, kept, new = ({"at": 1, "n": 1}, {"at": 2_000_000_000, "n": 2, "text": "a\u2028b"}, {"at": 2_000_000_001, "n": 3})
    line = lambda row: json.dumps(row, ensure_ascii=False) + "\n"  # noqa: E731
    # The last row was still being written when the prune read the file.
    path.write_text(line(old) + line(kept) + line(new)[:9], encoding="utf-8")
    loads = json.loads

    def meanwhile(text):
        monkeypatch.setattr(json, "loads", loads)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line(new)[9:])
        return loads(text)

    monkeypatch.setattr(json, "loads", meanwhile)
    dropped, _, freed = cli._prune_jsonl(str(path), 1_000_000_000, False)
    assert (dropped, freed) == (1, len(line(old)))
    assert [loads(row)["n"] for row in path.read_text(encoding="utf-8").split("\n") if row] == [2, 3]


def test_a_standing_report_survives_a_disk_that_takes_no_more(project, monkeypatch):
    path = Path(project["root"], "agent-mail", "20261120-0900-kiro-to-fable-BLOCKED-x.md")
    path.write_text("# x\n\nRepeat: 4 · last: 2026-11-20 09:00\n", encoding="utf-8")

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(storage, "replace_file_durably", full)
    assert A.bump_repeat(str(path), project) == 4
    assert "Repeat: 4" in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("way", ["mcp", "cli"])
def test_mail_to_anyone_is_not_called_acknowledged_when_that_cannot_be_written(project, tmp_path, monkeypatch, capsys, way):
    root = project["root"]
    name = "20261120-0900-fable-to-anyone-HANDOFF-x.md"
    Path(root, "agent-mail", name).write_text("# x\n", encoding="utf-8")
    assert A.mail_recipient_role(name, project, root=root) == "anyone"

    def ack():
        if way == "mcp":
            return mcp.call("polyctl_ack", {"id": name}, project, False, "implementer").get("error")
        args = SimpleNamespace(action="ack", type=name, body=None, to=None)
        return capsys.readouterr().out if cli.cmd_mail(project, args) else None

    # A file where the ledger's folder belongs: a write there fails as it does on a full disk.
    (tmp_path / ".polyctl").mkdir()
    (tmp_path / ".polyctl" / "ledger").write_text("", encoding="utf-8")
    append = A.mail_ledger_append
    with monkeypatch.context() as patched:
        patched.setattr(A, "mail_ledger_append", lambda _root, row: append(str(tmp_path), row))
        assert "mail.jsonl cannot be written" in ack()
    assert A.mail_log(root) == []
    assert not ack()
    assert [row["event"] for row in A.mail_log(root)] == ["consumed"]


def test_a_window_of_days_is_read_and_keeps_its_limit_hit(project, monkeypatch):
    monkeypatch.setattr(A, "_window_adapter", lambda: {"id": "x"})
    said = ["Codex CLI (OpenAI) 40%  weekly  resets in 2d 3h"]            # the line keyflip prints
    monkeypatch.setattr(A, "quota", lambda _adapter: said)
    window = A.provider_window("openai")
    assert (window["window"], window["resets_in"], window["resets_s"]) == ("weekly", "2d 3h", 2 * 86400 + 3 * 3600)
    root, now = project["root"], time.time()
    A.record_fanout(root, 4, done=1, errors=3, tokens=10, note="session limit")
    for ago in (360, 3600, 86400):
        monkeypatch.setattr(A.time, "time", lambda: now + ago)
        assert A.fanout_verdict(root, project, 3, provider="openai")["verdict"] == "limit-hit-recently", ago
    said[0] = "Codex CLI (OpenAI) 4%  weekly  resets in 6d 23h"         # a new window since
    assert A.fanout_verdict(root, project, 3, provider="openai")["verdict"] == "ok"


@pytest.mark.parametrize("line, name, length, resets", [
    ("Claude (Anthropic) 40%  7d  resets in 2d 3h 5m", "7d", 7 * 86400, 2 * 86400 + 3 * 3600 + 300),
    ("Claude (Anthropic) 40%  5h  resets in 4h43m", "5h", 5 * 3600, 4 * 3600 + 43 * 60),
    ("Gemini 40%  daily  resets in 3h 1m", "daily", 86400, 3 * 3600 + 60),
    ("Cursor 40%  monthly  resets in 12d", "monthly", 30 * 86400, 12 * 86400),
    ("Codex 40%  2880m  resets in 1d", "2880m", 2 * 86400, 86400),
    ("Kiro 40%  credits  resets in 2d", "?", None, 2 * 86400),
    ("Codex 40%  weekly  resets in <1m", "weekly", 7 * 86400, 0),
    ("Codex 40%  weekly", "weekly", 7 * 86400, 0),
])
def test_a_window_is_named_before_its_reset(monkeypatch, line, name, length, resets):
    monkeypatch.setattr(A, "_window_adapter", lambda: {"id": "x"})
    monkeypatch.setattr(A, "quota", lambda _adapter: [line])
    window = A.provider_window(line.split()[0])
    assert (window["window"], A.window_length(window["window"]), window["resets_s"]) == (name, length, resets)


@pytest.mark.skipif(os.name == "nt", reason="the fake keyflip is a POSIX shell script")
def test_a_rotation_keyflip_refused_is_told_as_that(project, tmp_path, monkeypatch):
    Path(S.machine_path()).write_text(json.dumps({"keyflip": {"rotation": "on"}}), encoding="utf-8")
    script = tmp_path / "bin" / "keyflip"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\necho 'no other account than jane.doe@example.invalid (jane)' >&2\nexit 1\n", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(script.parent) + os.pathsep + os.environ.get("PATH", ""))
    window = {"pct": 99, "window": "5h", "resets_in": "2h", "resets_s": 7200, "raw": "claude"}
    monkeypatch.setattr(A, "provider_window", lambda name="claude": window)
    told = A.rotate_if_exhausted(project, ["claude", "-p", "x"], "reviewer")
    assert (told["ok"], told["rotated"]) == (False, False)
    assert told["text"].endswith("it ended with 1 (no other account than [address] (jane))")
    monkeypatch.setattr(A, "provider_window", lambda name="claude": None)
    told = A.rotate_if_exhausted(project, ["claude", "-p", "x"], "reviewer")
    assert (told["ok"], told["text"]) == (True, "claude window unreadable")


def test_the_burn_is_measured_from_the_renewal_of_the_plan(project):
    now, day = 2_000_000_000, 86400
    path = _ledger(project, "credits.jsonl")

    def rate(*samples):
        path.write_text("".join(json.dumps({"at": now - ago, "used": used, "limit": 1000, "reset_at": reset,
                                            "account": "a", "adapter": "kiro"}) + "\n"
                                for ago, used, reset in samples), encoding="utf-8")
        return A.burn_rate(project["root"], "kiro", now=now)

    renewed = rate((2 * day, 900, now - day), (day // 2, 100, now + 30 * day), (0, 400, now + 30 * day))
    assert round(renewed["per_day"]) == 600 and renewed["before_reset"] is True
    # A small refund inside one period is no renewal.
    refund = rate((2 * day, 400, now + day), (day, 390, now + day), (0, 600, now + day))
    assert round(refund["per_day"]) == 100


def test_a_review_whose_runners_pid_went_to_another_process_is_not_in_flight(project):
    child = subprocess.Popen(["sleep", "60"] if os.name != "nt" else ["ping", "-n", "60", "127.0.0.1"],
                             stdout=subprocess.DEVNULL)
    try:
        start = A._process_start(child.pid, refresh=True)
        folder = Path(project["root"], ".polyctl", "reviews")
        folder.mkdir(parents=True, exist_ok=True)

        def flying(**named):
            state = dict({"id": "R-1", "state": "running", "pid": child.pid, "submitted_at": 1}, **named)
            (folder / "R-1.json").write_text(json.dumps(state), encoding="utf-8")
            seen = A.reviews_in_flight(project["root"])
            assert bool(seen) is cli._review_in_flight(state)
            return seen

        assert start and flying(pid_start=start) == ["R-1"]
        assert flying() == ["R-1"], "a run an older polyctl took: its pid alone decides"
        assert flying(pid_start="another start") == []
    finally:
        child.kill()
        child.wait()


def test_the_run_that_takes_a_review_keeps_when_its_process_started(project):
    (Path(project["root"]) / ".polyctl" / "reviews").mkdir(parents=True, exist_ok=True)
    cli._write_review_state(project["root"], {"id": "R-1", "state": "running", "submitted_at": 1})
    taken, why = cli._claim_review_run(project["root"], "R-1", 5)
    kept = cli._review_state(project["root"], "R-1")
    assert why is None and kept["pid_start"] == taken["pid_start"] == A._process_start(os.getpid())
    assert kept["pid_start"] and A.review_runner_alive(kept)


def test_what_a_subagent_kept_as_a_session_of_its_own_spent_counts_in_the_budget(project, tmp_path, monkeypatch):
    import sqlite3
    db, _ = make_store(tmp_path)
    add_session(db, "ses_child", "ses_one", 2500, "at work")
    add_session(db, "ses_grand", "ses_child", 2600, "at work below it")
    connection = sqlite3.connect(db)
    for message, spent in (("msg_a2", 10), ("msg_ses_child", 200), ("msg_ses_grand", 3000), ("msg_b1", 40000)):
        row = {"role": "assistant", "finish": "stop", "tokens": {"input": spent}}
        connection.execute("UPDATE message SET data = ? WHERE id = ?", (json.dumps(row), message))
    connection.commit()
    connection.close()
    shipped = A.package_adapters()["opencode"]
    monkeypatch.setattr(A, "implementer_adapter", lambda _cfg: shipped)
    unit, events, began = W._usage_events(project, tail_of(db, shipped), {})
    assert (unit, sum(grown for _, _, grown in events), began) == ("token", 3210, 1)


def test_a_button_another_project_sent_does_not_answer_this_ones_question(project, tmp_path, monkeypatch):
    root = project["root"]
    asked = A.ask(root, "which store?", ["sqlite", "files"])
    taps, answered = [], []
    monkeypatch.setattr(telegram, "config", lambda: {"token": "t", "chats": ["42"]})
    monkeypatch.setattr(telegram, "send", lambda text, root=None, keyboard=None: 1)
    monkeypatch.setattr(telegram, "_offset_path", lambda: str(tmp_path / "telegram-offset"))

    def api(_conf, method, **params):
        if method == "getUpdates":
            return {"ok": True, "result": taps}
        answered.append(params.get("text"))
        return {"ok": True}
    monkeypatch.setattr(telegram, "api", api)

    def tap(data):
        taps[:] = [{"update_id": 1, "callback_query": {"id": "c", "data": data, "message": {"chat": {"id": 42}}}}]
        telegram.poll(root, project)
        return A.decisions(root)[0].get("answer")
    assert not tap(telegram.button(str(tmp_path / "other"), asked["id"], "a")) and "another project" in answered[-1]
    assert tap(telegram.button(root, asked["id"], "b")) == "files"
