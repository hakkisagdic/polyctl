"""The mailbox is the project's own folder each time mail is written, read or taken away (FAB-1600).

The folder is looked up once the mail lock is taken and held open until the work in it is done. Where
it is no folder inside the project, the operation is refused, nothing outside the project is
read or changed, no folder is made, and whoever asked is told: the watchdog tells a person
and finishes its cycle, and the Telegram poller answers the sender and goes on to the next message.
"""
import contextlib
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from polyctl import cli, email, language, lib as A, storage, telegram, watchdog as W
from tests.scenarios import World

REFUSED = "the mailbox must be a folder inside the project"
NAME = "20260916-0900-fable-to-kiro-NOTE-a.md"
BODY = b"# a\n\nEXAMPLE message inside\n"
OTHER = b"# a\n\nEXAMPLE message elsewhere\n"
REAL_NOTIFY = W.notify


@pytest.fixture
def world(project, monkeypatch, tmp_path):
    return World(project, monkeypatch, tmp_path)


def _store(project, mode):
    """The project's root and config, with `mail.store` set to `mode`."""
    root = project["root"]
    stored = {key: value for key, value in project.items() if key != "root"}
    stored["mail"] = {"store": mode}
    Path(root, ".polyctl", "config.json").write_text(json.dumps(stored), encoding="utf-8")
    return root, A.load_config(root)


def _elsewhere(tmp_path, *names):
    """A folder that is not the project's, holding a file under each of `names`."""
    folder = tmp_path / "EXAMPLE-elsewhere"
    folder.mkdir()
    for name in names:
        (folder / name).write_bytes(OTHER)
    return folder


def _move_mailbox(root, folder):
    """Set the project's mailbox folder aside and have its name lead to `folder`."""
    box = Path(root, "agent-mail")
    box.rename(Path(root, "EXAMPLE-aside"))
    box.symlink_to(folder, target_is_directory=True)


def _restore_mailbox(root):
    box = Path(root, "agent-mail")
    box.unlink()
    Path(root, "EXAMPLE-aside").rename(box)


def _untouched(folder, *names):
    assert sorted(path.name for path in folder.iterdir()) == sorted(names)
    assert all((folder / name).read_bytes() == OTHER for name in names)


def _once_the_mail_lock_is_taken(monkeypatch, change):
    """Run `change` as the mail lock is first taken, before its holder does anything."""
    real, pending = storage._exclusive_lock, [change]

    @contextlib.contextmanager
    def locked(path, *args, **kwargs):
        with real(path, *args, **kwargs):
            if os.path.basename(path) == "write.lock" and pending:
                pending.pop()()
            yield

    monkeypatch.setattr(storage, "_exclusive_lock", locked)


def _once_the_mailbox_is_looked_up(monkeypatch, change):
    """Run `change` right after the mailbox is first looked up."""
    real, pending = A.contained_mailbox, [change]

    def looked_up(*args):
        found = real(*args)
        if pending:
            pending.pop()()
        return found

    monkeypatch.setattr(A, "contained_mailbox", looked_up)


MOMENTS = pytest.mark.parametrize("moment", [_once_the_mail_lock_is_taken, _once_the_mailbox_is_looked_up])


# ---- mail is written, taken in and taken away in the project's own folder ----------------------------


@MOMENTS
def test_write_mail_writes_only_in_the_projects_mailbox(project, tmp_path, monkeypatch, moment):
    root, cfg = _store(project, "deletion")
    folder = _elsewhere(tmp_path)
    moment(monkeypatch, lambda: _move_mailbox(root, folder))

    with pytest.raises(OSError, match=REFUSED):
        A.write_mail(root, cfg, NAME, "EXAMPLE message")

    _untouched(folder)
    assert A.mail_log(root) == []


@MOMENTS
def test_ingest_mail_takes_only_what_the_projects_mailbox_holds(project, tmp_path, monkeypatch, moment):
    root, cfg = _store(project, "append-only")
    folder = _elsewhere(tmp_path, NAME)
    moment(monkeypatch, lambda: _move_mailbox(root, folder))

    with pytest.raises(OSError, match=REFUSED):
        A.ingest_mail(root, cfg)

    _untouched(folder, NAME)
    assert A.mail_store_rows(root) == []
    assert not os.path.exists(A._store_path(root, NAME))


def test_handling_a_message_changes_only_the_projects_mailbox(project, tmp_path, monkeypatch):
    root, cfg = _store(project, "append-only")
    A.write_mail(root, cfg, NAME, "EXAMPLE message")
    folder = _elsewhere(tmp_path, NAME)
    _once_the_mailbox_is_looked_up(monkeypatch, lambda: _move_mailbox(root, folder))

    with pytest.raises(OSError, match=REFUSED):
        A.handle_message(root, cfg, NAME, "implementer", "applied")

    _untouched(folder, NAME)
    assert A.unhandled_messages(root) == [NAME]


def test_the_view_is_brought_in_line_only_in_the_projects_mailbox(project, tmp_path, monkeypatch):
    root, cfg = _store(project, "append-only")
    handled = NAME.replace("NOTE-a", "NOTE-b")
    A.write_mail(root, cfg, NAME, "EXAMPLE message")
    A.write_mail(root, cfg, handled, "EXAMPLE message")
    A.handle_message(root, cfg, handled, "implementer", "applied")
    folder = _elsewhere(tmp_path, handled)
    _once_the_mailbox_is_looked_up(monkeypatch, lambda: _move_mailbox(root, folder))

    with pytest.raises(OSError, match=REFUSED):
        A.sync_mail_view(root, cfg)

    _untouched(folder, handled)


def _by_path(monkeypatch):
    """The held folder as a path, as it is where a file is not opened relative to a folder."""
    @contextlib.contextmanager
    def folders(root, parts, make):
        folder = os.path.join(root, *parts)
        if make:
            os.makedirs(folder, exist_ok=True)
        yield folder if os.path.isdir(folder) else None

    monkeypatch.setattr(storage, "folders_held_open", lambda: False)
    monkeypatch.setattr(storage, "_folders_nt", folders)
    monkeypatch.setattr(storage, "_open_tree_nt", lambda path, flags, mode=0o666: os.open(path, flags, mode))


@pytest.mark.parametrize("folders", ["held-open", "by-path"])
def test_mail_goes_through_the_mailbox_whole_however_its_folder_is_held(project, monkeypatch, folders):
    root, cfg = _store(project, "append-only")
    box = Path(root, "agent-mail")
    box.rmdir()
    if folders == "by-path":
        _by_path(monkeypatch)

    assert A.sync_mail_view(root, cfg) == ([], []) and not box.exists()      # nothing waits, so none is made
    name = A.write_mail(root, cfg, NAME, "# a\n\nEXAMPLE message ışık\n", {"from": "fable", "to": "kiro"})
    again = A.write_mail(root, cfg, NAME, "EXAMPLE second message", {"from": "fable", "to": "kiro"})
    assert (name, again) == (NAME, NAME.replace(".md", "-2.md"))
    assert "EXAMPLE message ışık" in A.message_text(root, cfg, name)
    assert [(row["id"], row["from"], row["to"]) for row in A.mail_store_rows(root)] == \
        [(name, "fable", "kiro"), (again, "fable", "kiro")]

    (box / name).unlink()
    assert A.sync_mail_view(root, cfg) == ([name], [])
    assert (box / name).read_bytes() == A.message_body(root, name)
    assert A.handle_message(root, cfg, name, "implementer", "applied") and not (box / name).exists()
    A.remove_message(root, cfg, again)
    assert list(box.iterdir()) == []
    with pytest.raises(FileNotFoundError):
        A.message_text(root, cfg, again)
    assert A.unhandled_messages(root) == [again]


def _mail(action, **fields):
    return SimpleNamespace(action=action, **dict({"type": "INFO", "body": None, "topic": None}, **fields))


def test_mail_ack_takes_the_message_out_of_the_projects_mailbox_only(project, tmp_path, monkeypatch):
    root, cfg = _store(project, "deletion")
    A.write_mail(root, cfg, NAME, "EXAMPLE message")
    folder = _elsewhere(tmp_path, NAME)
    monkeypatch.setenv("POLYCTL_ROLE", "implementer")
    _once_the_mailbox_is_looked_up(monkeypatch, lambda: _move_mailbox(root, folder))

    with pytest.raises(OSError, match=REFUSED):
        cli.cmd_mail(cfg, _mail("ack", type=NAME))

    _untouched(folder, NAME)
    assert Path(root, "EXAMPLE-aside", NAME).is_file()
    assert [row["event"] for row in A.mail_log(root)] == ["written"]


def test_mail_ack_waits_for_the_mail_lock(project, monkeypatch):
    """A message is taken away under the lock its writer holds until the message is whole."""
    root, cfg = _store(project, "deletion")
    A.write_mail(root, cfg, NAME, "EXAMPLE message")
    monkeypatch.setenv("POLYCTL_ROLE", "implementer")
    seen = []
    _once_the_mail_lock_is_taken(monkeypatch, lambda: seen.append(Path(root, "agent-mail", NAME).is_file()))

    assert cli.cmd_mail(cfg, _mail("ack", type=NAME)) in (None, 0)

    assert seen == [True]
    assert not Path(root, "agent-mail", NAME).exists()


@pytest.mark.parametrize("action", ["read", "list"])
def test_mail_read_and_list_show_only_the_projects_mailbox(project, tmp_path, monkeypatch, capsys, action):
    root, cfg = _store(project, "deletion")
    A.write_mail(root, cfg, NAME, "EXAMPLE message")
    folder = _elsewhere(tmp_path)
    (folder / NAME).write_bytes(b"---\nfrom: EXAMPLE-elsewhere\nto: implementer\n---\nEXAMPLE message elsewhere\n")
    monkeypatch.setenv("POLYCTL_ROLE", "implementer")
    _once_the_mailbox_is_looked_up(monkeypatch, lambda: _move_mailbox(root, folder))

    with pytest.raises(OSError, match=REFUSED):
        cli.cmd_mail(cfg, _mail(action))

    assert "elsewhere" not in capsys.readouterr().out


def test_mail_read_shows_each_message_that_is_a_file_and_names_one_that_is_not(project, tmp_path, monkeypatch, capsys):
    root, cfg = _store(project, "deletion")
    linked = NAME.replace("NOTE-a", "NOTE-0")
    folder = _elsewhere(tmp_path, linked)
    Path(root, "agent-mail", linked).symlink_to(folder / linked)
    A.write_mail(root, cfg, NAME, "EXAMPLE message")
    monkeypatch.setenv("POLYCTL_ROLE", "implementer")

    assert cli.cmd_mail(cfg, _mail("read")) == 1

    captured = capsys.readouterr()
    assert "EXAMPLE message" in captured.out and "elsewhere" not in captured.out
    assert f"not shown: {linked}" in captured.err


# ---- the watchdog's cycle goes on, and a person is told once ---------------------------------------------


@pytest.mark.parametrize("mode", ["append-only", "deletion"])
def test_a_cycle_goes_on_past_a_mailbox_it_cannot_use(world, tmp_path, monkeypatch, mode):
    root, cfg = _store(world.cfg, mode)
    A.write_mail(root, cfg, NAME, "EXAMPLE message")
    folder = _elsewhere(tmp_path)
    _move_mailbox(root, folder)
    later = []
    monkeypatch.setattr(A, "record_progress", lambda *args: later.append("progress"))
    monkeypatch.setattr(A, "ping", lambda *args, **kwargs: later.append("ping"))

    trace = world.cycle(dry_run=False)

    assert later == ["progress", "ping"]
    assert any("working (" in line for line in trace), trace
    told = [notice for notice in world.notices if REFUSED in notice[1]]
    assert [(title, audience) for title, _, audience, _ in told] == [("proj: the mailbox cannot be used", "human")]
    assert [row["event"] for row in A.mail_log(root)] == ["written"]      # nothing was read as consumed
    _untouched(folder)


def test_a_person_is_told_once_of_a_mailbox_that_cannot_be_used(world, tmp_path, monkeypatch):
    root, _ = _store(world.cfg, "append-only")
    _move_mailbox(root, _elsewhere(tmp_path))
    rung = []
    monkeypatch.setattr(W, "notify", REAL_NOTIFY)
    monkeypatch.setattr(W, "desktop_notify", lambda title, msg, cfg=None: rung.append(title) or True)
    monkeypatch.setattr(telegram, "send", lambda *args, **kwargs: 0)
    monkeypatch.setattr(email, "send", lambda *args, **kwargs: True)

    for _ in range(3):
        world.cycle(dry_run=False)

    assert rung.count("proj: the mailbox cannot be used") == 1


def test_a_mail_lock_held_too_long_still_ends_the_cycle_and_says_so(world, monkeypatch):
    def held(root, cfg):
        raise storage.LedgerLockTimeout("timed out locking write.lock", "write.lock", 10.0)

    monkeypatch.setattr(A, "reconcile_mail_ledger", held)

    trace = world.cycle(dry_run=False)

    assert any("could not take write.lock in time" in line for line in trace), trace
    assert world.notices == []


# ---- a report that was not written is not called written -------------------------------------------------


def test_a_report_that_could_not_be_written_is_said_so_and_written_once_it_can_be(world, tmp_path, monkeypatch):
    root, _ = _store(world.cfg, "deletion")
    folder = _elsewhere(tmp_path)
    _move_mailbox(root, folder)
    world.transcript_age(900)
    monkeypatch.setattr(A, "anomalies", lambda *args, **kwargs: [{"kind": "stalled", "facts": ["EXAMPLE fact"]}])

    trace = world.cycle(dry_run=False)

    assert f"anomaly stalled: not reported: {REFUSED}" in trace
    assert not any("already reported" in line for line in trace)
    _untouched(folder)

    _restore_mailbox(root)
    trace = world.cycle(dry_run=False)

    assert "anomaly stalled: reported as watchdog-to-fable-ANOMALY-stalled.md" in trace
    assert Path(root, "agent-mail", "watchdog-to-fable-ANOMALY-stalled.md").is_file()


def test_a_report_that_already_waits_is_still_said_to_be_reported(world, monkeypatch):
    root, cfg = _store(world.cfg, "deletion")
    world.transcript_age(900)
    A.write_report(root, cfg, "stalled", ["EXAMPLE fact"])
    monkeypatch.setattr(A, "anomalies", lambda *args, **kwargs: [{"kind": "stalled", "facts": ["EXAMPLE fact"]}])

    assert "anomaly stalled: already reported" in world.cycle(dry_run=False)


# ---- no folder is made for a mailbox that is refused ----------------------------------------------------


@pytest.mark.parametrize("write", [
    lambda root, cfg: A.note(root, cfg, None, "EXAMPLE title", "EXAMPLE body"),
    lambda root, cfg: A.write_report(root, cfg, "stalled", ["EXAMPLE fact"]),
], ids=["note", "report"])
def test_a_refused_mailbox_is_not_made(project, tmp_path, write):
    cfg = dict(project, mailbox="../EXAMPLE-new/mail")

    with pytest.raises(OSError, match=REFUSED):
        write(project["root"], cfg)

    assert not (tmp_path / "EXAMPLE-new").exists()


@pytest.mark.parametrize("write", [
    lambda root, cfg: A.note(root, cfg, None, "EXAMPLE title", "EXAMPLE body"),
    lambda root, cfg: A.write_report(root, cfg, "stalled", ["EXAMPLE fact"]),
], ids=["note", "report"])
def test_a_mailbox_inside_the_project_is_made_when_it_is_missing(project, write):
    root, cfg = project["root"], dict(project, mailbox="EXAMPLE-new/mail")

    name = write(root, cfg)

    assert Path(root, "EXAMPLE-new", "mail", name).is_file()


# ---- the poller answers the sender and goes on ----------------------------------------------------------


@pytest.fixture
def phone(monkeypatch, tmp_path):
    """A bot with two messages waiting, which hands out only those past the offset it is asked for."""
    updates = [{"update_id": number, "message": {"text": text, "chat": {"id": 42}, "from": {"username": "a"}}}
               for number, text in ((7, "stop the deploy"), (8, "D-404 a"))]
    said, offset = [], tmp_path / "telegram-offset"

    def api(conf, method, **params):
        if method != "getUpdates":
            return {"ok": True}
        return {"ok": True, "result": [update for update in updates if update["update_id"] >= (params["offset"] or 0)]}

    monkeypatch.setattr(telegram, "config", lambda: {"token": "t", "chats": ["42"]})
    monkeypatch.setattr(telegram, "api", api)
    monkeypatch.setattr(telegram, "send", lambda text, root=None, keyboard=None: said.append(text) or 1)
    monkeypatch.setattr(telegram, "_offset_path", lambda: str(offset))
    return SimpleNamespace(said=said, offset=offset)


@pytest.mark.parametrize("chosen", ["en", "tr"])
def test_the_poller_answers_a_message_it_could_not_save_and_goes_on(project, tmp_path, phone, chosen):
    root = project["root"]
    stored = dict({key: value for key, value in project.items() if key != "root"}, language=chosen,
                  mailbox="../EXAMPLE-new/mail")
    Path(root, ".polyctl", "config.json").write_text(json.dumps(stored), encoding="utf-8")
    cfg = A.load_config(root)

    first = telegram.poll(root, cfg)

    assert first["written"] == [] and first["refused"] == 1
    assert phone.said == [language.text(cfg, "telegram.not-saved"),
                          language.text(cfg, "telegram.no-such-decision", id="D-404")]
    assert phone.offset.read_text(encoding="utf-8") == "9"
    assert not (tmp_path / "EXAMPLE-new").exists()

    assert telegram.poll(root, cfg)["refused"] == 0                       # the message is not met again
    assert len(phone.said) == 2


def test_the_poller_says_in_its_log_what_it_could_not_save(project, monkeypatch, capsys):
    monkeypatch.setattr(telegram, "poll", lambda root, cfg: {"written": [], "ignored_unauthorised": 0, "refused": 2})
    monkeypatch.setattr(telegram.sys, "argv", ["telegram", "-C", project["root"], "--once"])

    assert telegram.main() == 0

    assert f"2 message(s) not saved: {REFUSED}" in capsys.readouterr().out
