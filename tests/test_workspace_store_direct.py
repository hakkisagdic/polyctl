"""A workspace-meta store that names its directories by a scheme is read at the directory of the cwd alone.

kiro files a workspace's sessions in a directory named for the first 16 hex characters of the SHA-256 of
the workspace path. Reading the whole store (hundreds of directories, tens of thousands of sessions) to
keep the few that name the cwd made every command that loads the config slow.
"""
import builtins
import hashlib
import json
import os
import time

from polyctl import lib as A


def digest(path):
    return hashlib.sha256(path.encode("utf-8")).hexdigest()[:16]


def make_store(tmp_path, monkeypatch, scheme="sha256-16"):
    base = tmp_path / "store"
    base.mkdir()
    store = {"kind": "workspace-meta", "dir": str(base), "meta": "session.json",
             "transcript": "messages.jsonl", "workspaces": "workspacePaths", "title": "title", "status": "status"}
    if scheme:
        store["workspace_dir"] = scheme
    adapter = {"id": "fake", "sessions": store}
    monkeypatch.setattr(A, "package_adapters", lambda: {"fake": adapter})
    return base, store


def add_session(directory, name, paths, mtime, title="t"):
    folder = directory / name
    folder.mkdir(parents=True)
    (folder / "session.json").write_text(json.dumps({"workspacePaths": paths, "title": title, "status": "idle"}))
    transcript = folder / "messages.jsonl"
    transcript.write_text("{}\n")
    os.utime(transcript, (mtime, mtime))


def add_junk(base, count):
    for number in range(count):
        folder = base / f"junk{number:05d}" / "ses"
        folder.mkdir(parents=True)
        (folder / "session.json").write_text("not json")
        (folder / "messages.jsonl").write_text("{}\n")


def test_only_the_directory_of_the_cwd_is_listed_and_read(tmp_path, monkeypatch):
    base, _ = make_store(tmp_path, monkeypatch)
    cwd = str(tmp_path / "repo")
    add_junk(base, 300)
    home = base / digest(cwd)
    add_session(home, "old", [cwd], 1000)
    add_session(home, "new", [cwd], 2000)

    touched = []
    real_open, real_listdir = builtins.open, os.listdir
    monkeypatch.setattr(builtins, "open", lambda file, *a, **k: (touched.append(str(file)), real_open(file, *a, **k))[1])
    monkeypatch.setattr(os, "listdir", lambda path=".": (touched.append(str(path)), real_listdir(path))[1])
    found = A.store_sessions("fake", cwd)
    monkeypatch.undo()

    assert [row["session"] for row in found] == ["new", "old"]
    assert not [path for path in touched if "junk" in path]


def test_a_store_without_a_scheme_is_scanned_whole(tmp_path, monkeypatch):
    base, _ = make_store(tmp_path, monkeypatch, scheme=None)
    cwd = str(tmp_path / "repo")
    add_session(base / "any-name", "ses", [cwd], 1000)
    add_session(base / "other", "elsewhere", [str(tmp_path / "other")], 1000)

    assert [row["session"] for row in A.store_sessions("fake", cwd)] == ["ses"]


def test_an_unknown_scheme_is_scanned_whole(tmp_path, monkeypatch):
    base, _ = make_store(tmp_path, monkeypatch, scheme="md5")
    cwd = str(tmp_path / "repo")
    add_session(base / "any-name", "ses", [cwd], 1000)

    assert [row["session"] for row in A.store_sessions("fake", cwd)] == ["ses"]


def test_a_declared_scheme_with_no_cwd_finds_nothing(tmp_path, monkeypatch):
    base, _ = make_store(tmp_path, monkeypatch)
    add_session(base / "any-name", "ses", [""], 1000)

    assert A.store_sessions("fake", "") == []
    assert A.store_sessions("fake", None) == []


def test_a_cwd_given_through_a_symlink_finds_the_sessions_of_its_real_path(tmp_path, monkeypatch):
    base, _ = make_store(tmp_path, monkeypatch)
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    real_path = os.path.realpath(str(real))
    add_session(base / digest(real_path), "ses", [real_path], 1000)

    assert str(link) != real_path
    # the filter on the stored paths stays: the session names the real path, which is what is asked for
    assert [row["session"] for row in A.store_sessions("fake", real_path)] == ["ses"]
    assert A._workspace_dirs_for({"workspace_dir": "sha256-16"}, str(link)) == [digest(str(link)), digest(real_path)]
    add_session(base / digest(str(link)), "linked", [str(link)], 2000)
    assert [row["session"] for row in A.store_sessions("fake", str(link))] == ["linked"]


def test_the_directories_are_deduplicated_and_an_unknown_scheme_names_none(tmp_path):
    plain = str(tmp_path)
    assert A._workspace_dirs_for({"workspace_dir": "sha256-16"}, os.path.realpath(plain)) == [digest(os.path.realpath(plain))]
    assert A._workspace_dirs_for({"workspace_dir": "sha256-16"}, "") is None
    assert A._workspace_dirs_for({"workspace_dir": "other"}, plain) is None
    assert A._workspace_dirs_for({}, plain) is None


def test_a_name_that_is_not_there_is_skipped(tmp_path, monkeypatch):
    _, store = make_store(tmp_path, monkeypatch)
    assert list(A._workspace_sessions(store, ["0123456789abcdef"])) == []


def test_two_thousand_junk_directories_cost_nothing(tmp_path, monkeypatch):
    base, _ = make_store(tmp_path, monkeypatch)
    cwd = str(tmp_path / "repo")
    add_junk(base, 2000)
    add_session(base / digest(cwd), "ses", [cwd], 1000)

    started = time.monotonic()
    found = A.store_sessions("fake", cwd)
    assert time.monotonic() - started < 1.0
    assert [row["session"] for row in found] == ["ses"]


def test_a_declared_scheme_whose_directory_is_missing_reads_nothing_else(tmp_path, monkeypatch):
    base, _ = make_store(tmp_path, monkeypatch)
    cwd = str(tmp_path / "repo")
    add_junk(base, 2000)
    # a session of the cwd under another name: a full scan would find it, the declared scheme must not look
    add_session(base / "renamed-by-a-new-kiro", "ses", [cwd], 1000)
    assert not (base / digest(cwd)).exists()
    assert not (base / digest(os.path.realpath(cwd))).exists()

    touched = []
    real_open, real_listdir = builtins.open, os.listdir
    monkeypatch.setattr(builtins, "open", lambda file, *a, **k: (touched.append(str(file)), real_open(file, *a, **k))[1])
    monkeypatch.setattr(os, "listdir", lambda path=".": (touched.append(str(path)), real_listdir(path))[1])
    started = time.monotonic()
    found = A.store_sessions("fake", cwd)
    elapsed = time.monotonic() - started
    monkeypatch.undo()

    assert found == []
    assert elapsed < 1.0
    assert not [path for path in touched if "junk" in path or "renamed-by-a-new-kiro" in path]
