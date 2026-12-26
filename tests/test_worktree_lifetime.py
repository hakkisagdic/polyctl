import glob
import json
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from polyctl import cli, lib as A


def _git(cwd, *args):
    return subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def _worktree(root, tmp_path, name):
    path = tmp_path / name
    _git(root, "worktree", "add", "-q", "-b", name, str(path))
    (path / f"{name}.txt").write_text(name, encoding="utf-8")
    _git(path, "add", f"{name}.txt")
    _git(path, "commit", "-q", "-m", name)
    return path


def test_merged_and_rejected_worktrees_go_while_dirty_and_reviewed_ones_stay(project, tmp_path, capsys):
    root = project["root"]
    merged, dirty, reviewed, rejected = (_worktree(root, tmp_path, name)
                                         for name in ("merged", "dirty", "reviewed", "rejected"))
    for name in ("merged", "dirty", "reviewed"):
        _git(root, "merge", "-q", "--no-ff", "--no-edit", name)
    (dirty / "dirty.txt").write_text("changed, never committed", encoding="utf-8")
    (reviewed / ".polyctl" / "reviews").mkdir(parents=True)
    with open(reviewed / ".polyctl" / "reviews" / "R-1.json", "w", encoding="utf-8") as fh:
        json.dump({"id": "R-1", "state": "running", "pid": os.getpid(), "submitted_at": int(time.time())}, fh)
    (merged / ".polyctl").mkdir()
    (merged / ".polyctl" / "notes.jsonl").write_text('{"kept": true}\n', encoding="utf-8")
    rejected_head = _git(rejected, "rev-parse", "HEAD")
    with open(os.path.join(root, ".polyctl", "board.md"), "a", encoding="utf-8") as fh:
        fh.write(f"\n## rejected\n- [ABN] an abandoned slice · worktree: {rejected}\n")

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=False)) == 0
    assert merged.exists() and rejected.exists()

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0

    assert not merged.exists() and not rejected.exists()
    assert dirty.exists() and reviewed.exists()
    left = {os.path.realpath(fact["path"]) for fact in A.worktree_list(root)}
    assert left == {os.path.realpath(p) for p in (root, dirty, reviewed)}
    branches = _git(root, "branch", "--format=%(refname:short)").split()
    assert "merged" not in branches and "rejected" not in branches and "dirty" in branches
    archived = _git(root, "for-each-ref", "--format=%(objectname)", "refs/polyctl/archive/")
    assert rejected_head in archived.split()
    kept = glob.glob(os.path.join(A.HOME, ".polyctl", "archive", A.project_key(root), "worktree-merged-*", ".polyctl",
                                  "notes.jsonl"))
    assert len(kept) == 1
    out = capsys.readouterr().out
    assert "1 uncommitted product change(s)" in out and "review in flight: R-1" in out


def test_a_worktree_whose_directory_was_deleted_by_hand_goes_with_its_branch(project, tmp_path, capsys):
    import shutil
    root = project["root"]
    gone = _worktree(root, tmp_path, "gone")
    head = _git(gone, "rev-parse", "HEAD")
    shutil.rmtree(gone)                 # git still lists it, and would not delete a branch it lists as checked out

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0

    assert "its directory is gone" in capsys.readouterr().out
    assert "gone" not in _git(root, "branch", "--format=%(refname:short)").split()
    assert len(A.worktree_list(root)) == 1
    assert head in _git(root, "for-each-ref", "--format=%(objectname)", "refs/polyctl/archive/").split()


def _merged(root, tmp_path, name="merged"):
    path = _worktree(root, tmp_path, name)
    _git(root, "merge", "-q", "--no-ff", "--no-edit", name)
    return path


def _archive_hits(root, pattern):
    return glob.glob(os.path.join(A.HOME, ".polyctl", "archive", A.project_key(root), pattern))


def test_prune_archives_an_untracked_mailbox_file_before_the_worktree_goes(project, tmp_path, capsys):
    root = project["root"]
    merged = _merged(root, tmp_path)
    mail = merged / "agent-mail"
    mail.mkdir()
    body = b"keep this mailbox note byte for byte\n"
    note = mail / "note.md"
    note.write_bytes(body)
    expected = tmp_path / "expected-note.md"
    expected.write_bytes(body)

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0

    assert not merged.exists()
    assert os.path.isdir(os.path.join(root, "agent-mail"))
    kept = _archive_hits(root, "worktree-merged-*/agent-mail/note.md")
    assert len(kept) == 1 and kept[0].startswith(str(tmp_path))
    with open(kept[0], "rb") as fh:
        assert fh.read() == body
    diff = subprocess.run(["diff", str(expected), kept[0]], capture_output=True)
    assert diff.returncode == 0 and diff.stdout == b""


def test_prune_dry_run_lists_the_mailbox_archive_and_copies_nothing(project, tmp_path, capsys):
    root = project["root"]
    merged = _merged(root, tmp_path)
    mail = merged / "agent-mail"
    mail.mkdir()
    body = b"still in the worktree\n"
    note = mail / "note.md"
    note.write_bytes(body)

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=False)) == 0

    out = capsys.readouterr().out
    assert "archive agent-mail/ to " in out
    assert "would: archive agent-mail/ to " in out
    assert merged.exists() and note.read_bytes() == body
    assert "merged" in _git(root, "branch", "--format=%(refname:short)").split()
    assert not os.path.isdir(os.path.join(A.HOME, ".polyctl", "archive"))


def test_prune_archives_nothing_outside_when_the_mailbox_name_leaves_the_worktree(project, tmp_path, capsys):
    root = project["root"]
    merged = _merged(root, tmp_path)
    cfg_path = os.path.join(root, ".polyctl", "config.json")
    with open(cfg_path, encoding="utf-8") as fh:
        cfg = json.load(fh)
    cfg["mailbox"] = "../x"
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)
    project["mailbox"] = "../x"
    outside = tmp_path / "x"
    outside.mkdir()
    marker = outside / "secret.md"
    body = b"outside the worktree\n"
    marker.write_bytes(body)

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0

    out = capsys.readouterr().out
    assert "archive nothing for mailbox ../x: the mailbox name leaves the worktree" in out
    assert not merged.exists()
    assert marker.read_bytes() == body
    found = []
    for dirpath, dirnames, files in os.walk(tmp_path):
        dirnames[:] = [name for name in dirnames if not os.path.islink(os.path.join(dirpath, name))]
        for name in files:
            path = os.path.join(dirpath, name)
            if os.path.islink(path):
                continue
            with open(path, "rb") as fh:
                if fh.read() == body:
                    found.append(os.path.realpath(path))
    assert found == [os.path.realpath(marker)]


def test_prune_without_a_mailbox_folder_still_archives_polyctl_and_removes_the_worktree(project, tmp_path, capsys):
    root = project["root"]
    merged = _merged(root, tmp_path)
    (merged / ".polyctl").mkdir()
    (merged / ".polyctl" / "notes.jsonl").write_text('{"kept": true}\n', encoding="utf-8")
    assert not (merged / "agent-mail").exists()

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0

    assert not merged.exists()
    out = capsys.readouterr().out
    assert "archive .polyctl/ to " in out
    assert "archive agent-mail/" not in out and "archive nothing for mailbox" not in out
    kept = _archive_hits(root, "worktree-merged-*/.polyctl/notes.jsonl")
    assert len(kept) == 1 and open(kept[0], encoding="utf-8").read() == '{"kept": true}\n'
    assert _archive_hits(root, "worktree-merged-*/agent-mail") == []
    assert "merged" not in _git(root, "branch", "--format=%(refname:short)").split()


def _configure(project, **settings):
    path = os.path.join(project["root"], ".polyctl", "config.json")
    with open(path, encoding="utf-8") as fh:
        cfg = json.load(fh)
    cfg.update(settings)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)
    project.update(settings)


def _ignore(root, pattern):
    with open(os.path.join(root, ".git", "info", "exclude"), "a", encoding="utf-8") as fh:
        fh.write(f"\n{pattern}\n")


def _put(tree, rel, body):
    path = tree / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)


def _link(path, target):
    try:
        path.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"this host makes no symbolic link: {exc}")


def _archived(root):
    """{path in the archive of the worktree `merged`: its bytes}."""
    [archive] = _archive_hits(root, "worktree-merged-*")
    return {os.path.relpath(os.path.join(folder, name), archive).replace(os.sep, "/"):
            Path(folder, name).read_bytes() for folder, _, names in os.walk(archive) for name in names}


def test_prune_archives_a_mailbox_that_is_a_link_inside_the_worktree_as_files(project, tmp_path, capsys):
    """FAB-5768: the folder behind the link goes with the worktree, so its messages are copied, never the link alone."""
    root = project["root"]
    merged = _merged(root, tmp_path)
    _put(merged, "mail-real/note.md", b"only behind the link\n")
    _link(merged / "agent-mail", "mail-real")

    # The folder is no mailbox, so uncommitted files in it are changes that keep the worktree.
    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0
    assert "1 uncommitted product change(s)" in capsys.readouterr().out
    assert merged.exists() and _archive_hits(root, "worktree-*") == []

    # Once git ignores it nothing holds the worktree back.
    _ignore(root, "mail-real/")
    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0

    assert "done: archive agent-mail/ to " in capsys.readouterr().out
    assert not merged.exists()
    assert _archived(root) == {"agent-mail/note.md": b"only behind the link\n"}
    [kept] = _archive_hits(root, "worktree-merged-*/agent-mail")
    assert not os.path.islink(kept)


def test_prune_archives_the_configured_review_folder(project, tmp_path, capsys):
    """FAB-5768: the dirty check passes over the configured folder, which prune then deleted with no copy."""
    root = project["root"]
    merged = _merged(root, tmp_path)
    _configure(project, reviews="review-notes")
    _put(merged, "review-notes/R-1.md", b"VERDICT: APPROVED\n")

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=False)) == 0
    assert "would: archive review-notes/ to " in capsys.readouterr().out
    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0

    assert not merged.exists()
    assert _archived(root) == {"review-notes/R-1.md": b"VERDICT: APPROVED\n"}


@pytest.mark.parametrize("reviews,mailbox", [
    (".polyctl/reviews-kept", ".polyctl/mail"), ("notes/reviews", "notes"), ("notes", "notes/mail"), ("notes", "notes"),
])
def test_prune_copies_a_folder_inside_another_once(project, tmp_path, capsys, reviews, mailbox):
    root = project["root"]
    merged = _merged(root, tmp_path)
    _configure(project, reviews=reviews, mailbox=mailbox)
    wrote = {f"{reviews}/R-1.md": b"a review\n", f"{mailbox}/note.md": b"a message\n"}
    for rel, body in wrote.items():
        _put(merged, rel, body)

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0

    assert capsys.readouterr().out.count("done: archive ") == 1
    assert not merged.exists() and _archived(root) == wrote


def test_prune_stops_before_a_folder_whose_archived_parent_holds_only_a_link_to_it(project, tmp_path, capsys):
    root = project["root"]
    merged = _merged(root, tmp_path)
    _configure(project, mailbox=".polyctl/mail")
    _ignore(root, "mail-real/")          # an uncommitted change there would keep the worktree before any copy
    _put(merged, "mail-real/note.md", b"only behind the link\n")
    (merged / ".polyctl").mkdir()
    _link(merged / ".polyctl" / "mail", os.path.join("..", "mail-real"))

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 1

    assert "stopped" in capsys.readouterr().out
    assert (merged / "mail-real" / "note.md").read_bytes() == b"only behind the link\n"


def test_an_untracked_agent_mail_that_is_not_the_mailbox_keeps_the_worktree(project, tmp_path, capsys):
    """FAB-5768: it passed the dirty check as the mailbox and went with the worktree, copied nowhere."""
    root = project["root"]
    merged = _merged(root, tmp_path)
    _configure(project, mailbox="post")
    _put(merged, "agent-mail/draft.txt", b"nobody committed this\n")
    _put(merged, "post/note.md", b"a message\n")

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0

    assert "1 uncommitted product change(s)" in capsys.readouterr().out
    assert (merged / "agent-mail" / "draft.txt").read_bytes() == b"nobody committed this\n"
    assert _archive_hits(root, "worktree-*") == []

    # What git ignores is no change, and the .gitignore polyctl writes names agent-mail/ whatever the mailbox is called.
    _ignore(root, "agent-mail/")
    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0
    assert not merged.exists()
    assert _archived(root) == {"agent-mail/draft.txt": b"nobody committed this\n", "post/note.md": b"a message\n"}


@pytest.mark.parametrize("path", [
    ".claude/notes/plan.md",        # untracked, in a directory a harness keeps in the repository
    ".claude/settings.json",        # tracked there, and changed since
    "agent-mail",                   # a file where the mailbox directory is expected
])
def test_what_the_dirty_check_passes_over_is_archived(project, tmp_path, path):
    root = project["root"]
    _put(Path(root), ".claude/settings.json", b"{}\n")
    _git(root, "add", "-f", ".claude/settings.json")
    _git(root, "commit", "-q", "-m", "settings")
    merged = _merged(root, tmp_path)
    _put(merged, path, b"only in this worktree\n")
    assert A.product_dirty(str(merged), project) == []

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0

    assert not merged.exists()
    assert _archived(root)[path] == b"only in this worktree\n"


def test_untracked_work_is_seen_whatever_git_is_told_to_show(project, tmp_path, capsys):
    root = project["root"]
    merged = _merged(root, tmp_path)
    _git(root, "config", "status.showUntrackedFiles", "no")
    _put(merged, ".claude/notes.md", b"only here\n")
    _put(merged, "draft.txt", b"only here too\n")

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0
    assert "1 uncommitted product change(s)" in capsys.readouterr().out and (merged / "draft.txt").exists()

    (merged / "draft.txt").unlink()
    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0
    assert not merged.exists() and _archived(root)[".claude/notes.md"] == b"only here\n"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs links and a FIFO")
def test_a_harness_directory_that_is_a_link_is_archived_as_one_and_a_fifo_is_passed_over(project, tmp_path):
    root = project["root"]
    merged = _merged(root, tmp_path)
    _put(tmp_path, "person/.credentials.json", b"a login\n")
    os.symlink(tmp_path / "person", merged / ".claude")
    _put(merged, ".codex/notes.md", b"only here\n")
    os.mkfifo(merged / ".codex" / "pipe")

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0

    assert not merged.exists() and (tmp_path / "person" / ".credentials.json").exists()
    [archive] = _archive_hits(root, "worktree-*")
    assert os.path.islink(os.path.join(str(archive), ".claude"))
    assert sorted(os.listdir(os.path.join(str(archive), ".codex"))) == ["notes.md"]


def test_a_harness_directory_as_it_was_committed_is_not_archived(project, tmp_path):
    root = project["root"]
    _put(Path(root), ".claude/settings.json", b"{}\n")
    _git(root, "add", "-f", ".claude/settings.json")
    _git(root, "commit", "-q", "-m", "settings")
    merged = _merged(root, tmp_path)

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0

    assert not merged.exists() and _archive_hits(root, "worktree-*") == []


def test_prune_says_which_review_folder_name_it_does_not_copy(project, tmp_path, capsys):
    root = project["root"]
    merged = _merged(root, tmp_path)
    _configure(project, reviews="../reviews")
    _put(tmp_path, "reviews/R-1.md", b"outside the worktree\n")

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0

    assert "archive nothing for reviews ../reviews: the reviews name leaves the worktree" in capsys.readouterr().out
    assert not merged.exists() and _archive_hits(root, "worktree-*") == []
    assert (tmp_path / "reviews" / "R-1.md").read_bytes() == b"outside the worktree\n"


def _commit(tree, name):
    _put(Path(tree), f"{name}.txt", b"committed late\n")
    _git(tree, "add", f"{name}.txt")
    _git(tree, "commit", "-q", "-m", name)
    return _git(tree, "rev-parse", "HEAD")


def _at_look(monkeypatch, tree, look, act):
    """Run `act` once prune has looked for uncommitted changes in `tree` for the `look`th time since the facts."""
    seen, dirty = [], A.product_dirty

    def product_dirty(path, *args, **kwargs):
        out = dirty(path, *args, **kwargs)
        if os.path.realpath(path) == os.path.realpath(tree):
            seen.append(path)
            if len(seen) == look:
                act()
        return out
    monkeypatch.setattr(A, "product_dirty", product_dirty)


@pytest.mark.parametrize("look", [1, 2])
def test_a_commit_made_before_the_worktree_goes_keeps_it(project, tmp_path, monkeypatch, capsys, look):
    """FAB-5768: prune archived the tip it had read, removed the worktree and deleted the branch with the new commit."""
    root = project["root"]
    merged = _merged(root, tmp_path)
    [fact] = [fact for fact in A.worktree_facts(root, project) if fact["branch"] == "merged"]
    late = []
    _at_look(monkeypatch, merged, look, lambda: late.append(_commit(merged, "late")))

    with pytest.raises(RuntimeError, match="keep the worktree and look again"):
        A.prune_worktree(root, fact, apply=True)

    assert merged.exists() and _git(root, "rev-parse", "merged") == late[0]
    # Facts read before a commit are no permission to delete it either.
    with pytest.raises(RuntimeError, match="the branch merged moved since polyctl read it"):
        A.prune_worktree(root, fact, apply=True)
    assert merged.exists() and _git(root, "rev-parse", "merged") == late[0]


def test_a_branch_that_moves_while_its_worktree_is_removed_stays(project, tmp_path, monkeypatch):
    root = project["root"]
    merged = _merged(root, tmp_path)
    late = _commit(root, "elsewhere")
    [fact] = [fact for fact in A.worktree_facts(root, project) if fact["branch"] == "merged"]
    cleanup = A._git_worktree_cleanup

    def then_move(where, *args):
        out = cleanup(where, *args)
        if args[0] == "prune":
            _git(root, "update-ref", "refs/heads/merged", late)
        return out
    monkeypatch.setattr(A, "_git_worktree_cleanup", then_move)

    with pytest.raises(RuntimeError, match="the branch stays"):
        A.prune_worktree(root, fact, apply=True)

    assert not merged.exists() and _git(root, "rev-parse", "merged") == late


@pytest.mark.parametrize("gone", [False, True])
def test_a_commit_on_no_branch_stays_reachable(project, tmp_path, capsys, gone):
    """FAB-5768: a detached worktree's commits went with it, on no ref."""
    import shutil
    root = project["root"]
    tree = tmp_path / "detached"
    _git(root, "worktree", "add", "-q", "--detach", str(tree))
    head = _commit(tree, "only-here")
    if gone:
        shutil.rmtree(tree)
    else:
        with open(os.path.join(root, ".polyctl", "board.md"), "a", encoding="utf-8") as fh:
            fh.write(f"\n## rejected\n- [ABN] an abandoned slice · worktree: {tree}\n")

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=False)) == 0
    assert f"would: keep the detached commit {head[:12]} at refs/polyctl/archive/detached/" in capsys.readouterr().out
    assert _git(root, "for-each-ref", "refs/polyctl/archive/") == ""
    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0

    assert not tree.exists() and len(A.worktree_list(root)) == 1
    assert _git(root, "for-each-ref", "--format=%(objectname)", "refs/polyctl/archive/detached/") == head


@pytest.mark.parametrize("setting", ["reviews", "mailbox"])
def test_a_name_the_dirty_check_reads_and_prune_cannot_copy_by_keeps_the_worktree(project, tmp_path, capsys, setting):
    """FAB-5768: `a/../rev2` passed the dirty check as `rev2`, was refused as a name to copy, and went uncopied."""
    root = project["root"]
    merged = _merged(root, tmp_path)
    _configure(project, **{setting: "a/../rev2"})
    _put(merged, "rev2/R-1.md", b"VERDICT: APPROVED\n")

    for yes in (False, True):
        assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=yes)) == 1
        out = capsys.readouterr().out
        assert "stopped: rev2 holds files no commit has" in out
        assert f"write {setting} as rev2 in .polyctl/config.json" in out
        assert (merged / "rev2" / "R-1.md").exists() and _archive_hits(root, "worktree-*") == []

    # Written as advised, it is archived.
    _configure(project, **{setting: "rev2"})
    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0
    assert not merged.exists() and _archived(root) == {"rev2/R-1.md": b"VERDICT: APPROVED\n"}


def test_such_a_name_for_a_folder_prune_archives_anyway_stops_nothing(project, tmp_path):
    root = project["root"]
    merged = _merged(root, tmp_path)
    _configure(project, mailbox="a/../agent-mail")
    _put(merged, "agent-mail/note.md", b"a message\n")

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0

    assert not merged.exists() and _archived(root) == {"agent-mail/note.md": b"a message\n"}


def test_a_review_name_that_is_a_file_is_archived(project, tmp_path):
    root = project["root"]
    merged = _merged(root, tmp_path)
    _configure(project, reviews="reviews.md")
    _put(merged, "reviews.md", b"VERDICT: APPROVED\n")
    assert A.product_dirty(str(merged), project) == []

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0

    assert not merged.exists() and _archived(root) == {"reviews.md": b"VERDICT: APPROVED\n"}


def test_a_harness_file_git_ignores_is_archived(project, tmp_path):
    root = project["root"]
    _put(Path(root), ".claude/settings.json", b"{}\n")
    _git(root, "add", "-f", ".claude/settings.json")
    _git(root, "commit", "-q", "-m", "settings")
    merged = _merged(root, tmp_path)
    _ignore(root, ".claude/settings.local.json")
    _put(merged, ".claude/settings.local.json", b"only here\n")

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0

    assert not merged.exists() and _archived(root)[".claude/settings.local.json"] == b"only here\n"


def test_prune_names_what_git_ignores_and_nothing_archives(project, tmp_path, capsys):
    """FAB-5768: an ignored `.env` holds no worktree back and went with it, and nothing said so."""
    root = project["root"]
    merged = _merged(root, tmp_path)
    for pattern in (".env", "build/", "*.log", "agent-mail/"):
        _ignore(root, pattern)
    _put(merged, ".env", b"NAME=a-value-nobody-prints\n")
    _put(merged, "build/out.bin", b"x")
    _put(merged, "agent-mail/note.md", b"archived\n")

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=False)) == 0
    out = capsys.readouterr().out
    assert "would: delete what git ignores, archived nowhere: .env, build/\n" in out and "a-value" not in out

    for index in range(12):
        _put(merged, f"{index:02}.log", b"x")
    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0
    out = capsys.readouterr().out
    assert "done: delete what git ignores, archived nowhere: .env, 00.log" in out and "08.log and 4 more\n" in out
    assert not merged.exists()


def test_the_doctor_names_worktrees_that_may_go_with_their_size(project, tmp_path):
    root = project["root"]
    _worktree(root, tmp_path, "landed")
    _git(root, "merge", "-q", "--no-ff", "--no-edit", "landed")

    text = "\n".join(cli._worktree_lines(project))

    # Git names a worktree with forward slashes on every platform.
    assert "1 may go" in text and "merged into" in text and str(tmp_path / "landed").replace(os.sep, "/") in text


@pytest.mark.parametrize("mark", ["--skip-worktree", "--assume-unchanged"])
def test_a_change_git_was_told_not_to_look_at_keeps_the_worktree(project, tmp_path, capsys, mark):
    """`git status` passes over such a file, and the change in it was deleted with nobody told (FAB-5768)."""
    root = project["root"]
    merged = _merged(root, tmp_path)
    [facts] = [fact for fact in A.worktree_facts(root, project) if fact["branch"] == "merged"]
    _git(merged, "update-index", mark, "merged.txt")
    os.utime(merged / "merged.txt", (1, 1))                     # touched, and as it was committed: no change
    assert A._changes_git_hides(str(merged)) == []
    (merged / "merged.txt").write_text("mine alone", encoding="utf-8")
    assert _git(merged, "status", "--porcelain") == ""

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0
    assert "1 changed file(s) git was told not to look at: merged.txt" in capsys.readouterr().out
    with pytest.raises(RuntimeError, match="git was told not to look at: merged.txt"):
        A.prune_worktree(root, facts, apply=True)
    assert (merged / "merged.txt").read_text(encoding="utf-8") == "mine alone"

    # A sparse checkout marks each file it leaves out: none of them is a change of anyone's.
    (merged / "merged.txt").unlink()
    _git(merged, "update-index", "--skip-worktree", "merged.txt")
    assert A._changes_git_hides(str(merged)) == []


def test_a_commit_left_on_a_detached_head_stays_reachable(project, tmp_path, capsys):
    """The branch was checked out again: only the worktree's own log of HEAD held the commit (FAB-5768)."""
    root = project["root"]
    merged = _merged(root, tmp_path)
    _git(merged, "checkout", "-q", "--detach")
    first = _commit(merged, "first")
    left = _commit(merged, "left")
    _git(merged, "checkout", "-q", first)                       # its child holds it: one ref keeps both
    _git(merged, "checkout", "-q", "merged")

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=False)) == 0
    assert f"would: keep {left[:12]}, committed on a detached HEAD and on no branch, at " in capsys.readouterr().out
    assert _git(root, "for-each-ref", "refs/polyctl/archive/") == ""
    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0

    assert not merged.exists()
    assert _git(root, "for-each-ref", "--format=%(objectname)", "refs/polyctl/archive/detached/") == left


@pytest.mark.parametrize("asked", ["log", "rev-list"])
def test_a_log_of_head_git_cannot_read_keeps_the_worktree(project, tmp_path, monkeypatch, asked):
    """Read as "no commit was left", it let the commit go with the worktree and told nobody (FAB-5768)."""
    root = project["root"]
    merged = _merged(root, tmp_path)
    _git(merged, "checkout", "-q", "--detach")
    left = _commit(merged, "left")
    _git(merged, "checkout", "-q", "merged")
    [facts] = [fact for fact in A.worktree_facts(root, project) if fact["branch"] == "merged"]
    real = A.run_as_group

    def slow(argv, timeout, **kwargs):
        if asked in argv[1:3]:
            raise subprocess.TimeoutExpired(argv, timeout)
        return real(argv, timeout, **kwargs)

    monkeypatch.setattr(A, "run_as_group", slow)
    with pytest.raises(RuntimeError, match="cannot measure git tree"):
        A.prune_worktree(root, facts, apply=True)
    assert _git(merged, "cat-file", "-t", left) == "commit"
    monkeypatch.setattr(A, "run_as_group", real)
    assert A._left_detached(root, str(merged)) == [left]


@pytest.mark.parametrize("lost", ["deleted", "closed"])
def test_a_log_of_head_that_is_gone_keeps_the_worktree(project, tmp_path, lost):
    """Git answers with the branch's log then and says nothing: the commit went with the worktree (FAB-5768)."""
    root = project["root"]
    merged = _merged(root, tmp_path)
    _git(merged, "checkout", "-q", "--detach")
    left = _commit(merged, "left")
    _git(merged, "checkout", "-q", "merged")
    [facts] = [fact for fact in A.worktree_facts(root, project) if fact["branch"] == "merged"]
    log = merged / _git(merged, "rev-parse", "--git-path", "logs/HEAD")
    if lost == "deleted":
        log.unlink()
    else:
        log.chmod(0)
        if os.access(log, os.R_OK):
            pytest.skip("this user reads a file closed to it")

    with pytest.raises(RuntimeError, match="log of HEAD is lost"):
        A.prune_worktree(root, facts, apply=True)
    assert merged.exists() and _git(merged, "cat-file", "-t", left) == "commit"

    _git(root, "config", "core.logAllRefUpdates", "false")      # the person keeps no such log at all
    assert A._left_detached(root, str(merged)) == []


def test_a_log_of_head_git_has_expired_lets_a_landed_worktree_go(project, tmp_path):
    """`git gc` empties the log of a worktree that rested past gc.reflogExpire: nothing was lost there."""
    root = project["root"]
    merged = _merged(root, tmp_path)
    _git(merged, "reflog", "expire", "--expire=now", "--all")
    assert (merged / _git(merged, "rev-parse", "--git-path", "logs/HEAD")).stat().st_size == 0

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0
    assert not merged.exists()


def test_a_worktree_that_stays_does_not_keep_the_next_one(project, tmp_path, capsys):
    root = project["root"]
    merged = _merged(root, tmp_path)
    (merged / "semantic-review").mkdir()
    (merged / "semantic-review" / "note.json").write_text("{}")
    _git(root, "worktree", "add", "-q", "-b", "later", str(tmp_path / "z-later"))
    (merged / _git(merged, "rev-parse", "--git-path", "logs/HEAD")).unlink()

    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 1
    out = capsys.readouterr().out
    assert "stopped" in out and "log of HEAD is lost" in out
    assert merged.exists() and not (tmp_path / "z-later").exists(), out
    assert not _archive_hits(root, "worktree-merged*"), "a worktree that stays was copied all the same"


def test_a_worktree_without_a_commit_has_no_log_to_ask(project, tmp_path):
    """An orphan branch before its first commit: git names no HEAD to read a log of, and there is none."""
    unborn = tmp_path / "unborn"
    subprocess.run(["git", "init", "-q", str(unborn)], check=True)

    assert A._left_detached(str(unborn), str(unborn)) == []


def test_a_commit_git_has_deleted_since_is_passed_over(project, tmp_path):
    root = project["root"]
    merged = _merged(root, tmp_path)
    _git(merged, "checkout", "-q", "--detach")
    gone = _commit(merged, "gone")
    _git(merged, "checkout", "-q", "merged")
    common = Path(_git(merged, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    (common / "objects" / gone[:2] / gone[2:]).unlink()

    assert A._left_detached(root, str(merged)) == []


def test_marks_git_cannot_list_keep_the_worktree(project, tmp_path, monkeypatch):
    root = project["root"]
    merged = _merged(root, tmp_path)

    def unreadable(tree):
        raise RuntimeError("cannot measure git tree: git failed")

    monkeypatch.setattr(A, "_changes_git_hides", unreadable)
    [facts] = [fact for fact in A.worktree_facts(root, project) if fact["branch"] == "merged"]
    assert not facts["may_go"]
    assert "the files git was told not to look at cannot be read" in "; ".join(facts["keep"])
    assert cli.cmd_worktrees(project, SimpleNamespace(action="prune", yes=True)) == 0
    assert merged.exists()
