"""ingest_mail must not store a message whose file is still empty.

write_mail creates the view under `.polyctl/mail/write.lock` and writes the body before it lets
the lock go. ingest_mail takes that same lock for the read and the store, and leaves an empty
view for the next pass, so an empty body is never recorded under a digest the id then keeps.
"""
import hashlib
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from polyctl import cli, lib as A, mcp, storage


NAME = "20260916-0900-fable-to-kiro-NOTE-a.md"
BODY = b"# a\n\nthe full body\n"


def _append_only(project):
    root = project["root"]
    stored = {key: value for key, value in project.items() if key != "root"}
    stored["mail"] = {"store": "append-only"}
    with open(os.path.join(root, ".polyctl", "config.json"), "w", encoding="utf-8") as fh:
        json.dump(stored, fh)
    return root, A.load_config(root)


def _view(root, name, body):
    path = os.path.join(root, "agent-mail", name)
    with open(path, "wb") as fh:
        fh.write(body)
    return path


def _digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _messages(root):
    return [row for row in A.mail_store_rows(root) if row.get("event") == "message"]


def test_a_fully_written_message_is_stored_with_its_digest(project):
    root, cfg = _append_only(project)
    _view(root, NAME, BODY)

    assert A.ingest_mail(root, cfg) == [NAME]

    rows = _messages(root)
    assert [row["id"] for row in rows] == [NAME]
    assert rows[0]["digest"] == _digest(BODY)
    assert open(A._store_path(root, NAME), "rb").read() == BODY


def test_an_empty_view_is_left_until_the_body_is_written(project):
    """A writer has created the file and not the body. Storing that empty read would keep the id forever."""
    root, cfg = _append_only(project)
    path = _view(root, NAME, b"")

    assert A.ingest_mail(root, cfg) == []
    assert _messages(root) == []
    assert not os.path.exists(A._store_path(root, NAME))

    with open(path, "wb") as fh:
        fh.write(BODY)
    assert A.ingest_mail(root, cfg) == [NAME]

    rows = _messages(root)
    assert [row["id"] for row in rows] == [NAME]
    assert rows[0]["digest"] == _digest(BODY)
    assert open(A._store_path(root, NAME), "rb").read() == BODY


def test_ingest_mail_waits_until_the_write_lock_is_released(project, monkeypatch):
    """The write lock is held, as another process holds it while write_mail fills the file. ingest_mail
    runs on a thread and stores the message only after that hold ends."""
    root, cfg = _append_only(project)
    _view(root, NAME, BODY)
    lock = os.path.join(root, ".polyctl", "mail", "write.lock")
    holding, release = threading.Event(), threading.Event()
    waiting, finished = threading.Event(), threading.Event()
    result, errors = [], []

    def hold():
        try:
            with storage._exclusive_lock(lock):
                holding.set()
                release.wait(timeout=30)
        except BaseException as exc:
            errors.append(exc)

    def run():
        try:
            result.append(A.ingest_mail(root, cfg))
        except BaseException as exc:
            errors.append(exc)
        finally:
            finished.set()

    worker = threading.Thread(target=run, daemon=True)
    real_sleep = storage.time.sleep

    def notice(seconds):
        # Raised from the lock's own wait, while this thread is blocked on write.lock.
        if threading.current_thread() is worker:
            waiting.set()
        real_sleep(seconds)

    monkeypatch.setattr(storage.time, "sleep", notice)
    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    try:
        assert holding.wait(timeout=30), errors
        worker.start()
        assert waiting.wait(timeout=30), errors
        assert not finished.is_set()
        assert _messages(root) == []
        release.set()
        assert finished.wait(timeout=30), errors
    finally:
        release.set()
        holder.join(timeout=30)
        if worker.ident is not None:
            worker.join(timeout=30)

    assert errors == [] and result == [[NAME]]
    rows = _messages(root)
    assert [row["id"] for row in rows] == [NAME]
    assert rows[0]["digest"] == _digest(BODY)


@pytest.mark.parametrize("operation", ["write", "ingest"])
def test_mail_write_lock_expires_after_ten_seconds(project, monkeypatch, operation):
    root, cfg = _append_only(project)
    lock = os.path.join(root, ".polyctl", "mail", "write.lock")
    ticks = iter((0.0, 9.99, 10.0))
    waits = []

    with storage._exclusive_lock(lock), monkeypatch.context() as clock:
        clock.setattr(storage, "time", SimpleNamespace(monotonic=lambda: next(ticks), sleep=waits.append))
        with pytest.raises(storage.LedgerLockTimeout) as timed_out:
            if operation == "write":
                A.write_mail(root, cfg, NAME, "EXAMPLE message")
            else:
                A.ingest_mail(root, cfg)

    assert len(waits) == 1
    assert timed_out.value.path == lock
    assert timed_out.value.timeout == 10.0


@pytest.mark.parametrize("action", ["read", "send", "ack"])
def test_mail_command_refuses_a_mailbox_link_outside_the_project(project, tmp_path, monkeypatch, capsys, action):
    outside = tmp_path / "EXAMPLE-outside"
    outside.mkdir()
    link = Path(project["root"], "EXAMPLE-mail-link")
    link.symlink_to(outside, target_is_directory=True)
    message = outside / NAME
    message.write_bytes(b"EXAMPLE outside message\n")
    cfg = dict(project, mailbox=link.name)
    monkeypatch.setenv("POLYCTL_ROLE", "implementer")
    args = SimpleNamespace(action=action, type=NAME if action == "ack" else "note",
                           body="EXAMPLE outbound message", topic="EXAMPLE", mail_to="implementer")

    assert cli.cmd_mail(cfg, args) == 1
    captured = capsys.readouterr()
    assert "mailbox must be a folder inside the project" in captured.out + captured.err
    assert "EXAMPLE outside message" not in captured.out
    assert list(outside.iterdir()) == [message]
    assert message.read_bytes() == b"EXAMPLE outside message\n"


@pytest.mark.parametrize("operation", ["write", "ingest", "handle", "sync"])
def test_mail_store_operations_refuse_a_mailbox_link_outside_the_project(project, tmp_path, operation):
    root, cfg = _append_only(project)
    A.write_mail(root, cfg, NAME, "EXAMPLE saved message")
    outside = tmp_path / "EXAMPLE-outside"
    outside.mkdir()
    link = Path(root, "EXAMPLE-mail-link")
    link.symlink_to(outside, target_is_directory=True)
    cfg = dict(cfg, mailbox=link.name)

    with pytest.raises(OSError, match="mailbox must be a folder inside the project"):
        if operation == "write":
            A.write_mail(root, cfg, NAME, "EXAMPLE outbound message")
        elif operation == "ingest":
            A.ingest_mail(root, cfg)
        elif operation == "handle":
            A.handle_message(root, cfg, NAME, "implementer", "applied")
        else:
            A.sync_mail_view(root, cfg)

    assert list(outside.iterdir()) == []
    assert A.unhandled_messages(root) == [NAME]


def test_mail_command_reads_sends_and_acknowledges_through_an_in_project_link(project, monkeypatch, capsys):
    root, cfg = _append_only(project)
    box = Path(root, "agent-mail")
    link = Path(root, "EXAMPLE-mail-link")
    link.symlink_to(box, target_is_directory=True)
    cfg = dict(cfg, mailbox=link.name)
    monkeypatch.setenv("POLYCTL_ROLE", "architect")
    args = SimpleNamespace(action="send", type="note", body="EXAMPLE message",
                           topic="EXAMPLE", mail_to="implementer")

    assert cli.cmd_mail(cfg, args) in (None, 0)
    name = capsys.readouterr().out.strip()
    assert (box / name).is_file()

    monkeypatch.setenv("POLYCTL_ROLE", "implementer")
    assert cli.cmd_mail(cfg, SimpleNamespace(action="read")) in (None, 0)
    assert "EXAMPLE message" in capsys.readouterr().out
    assert cli.cmd_mail(cfg, SimpleNamespace(action="ack", type=name, body="applied")) in (None, 0)
    assert not (box / name).exists()
    assert A.unhandled_messages(root) == []


def test_polyctl_ack_in_append_only_mode_records_the_handled_row(project):
    root, cfg = _append_only(project)
    implementer, architect = A.mail_names(cfg)
    name = f"20260916-0902-{architect}-to-{implementer}-DECISION-go.md"
    assert A.write_mail(root, cfg, name, "# go\n\nApply it.\n",
                        {"kind": "decision", "from": architect, "to": implementer}) == name

    assert mcp.call("polyctl_ack", {"id": name, "outcome": "applied"}, cfg, False, "implementer") == {
        "acknowledged": name, "outcome": "applied"}

    handled = [row for row in A.mail_store_rows(root) if row.get("event") == "handled"]
    assert [(row["id"], row["by"], row["outcome"]) for row in handled] == [(name, "implementer", "applied")]
    assert name not in A.unhandled_messages(root)
