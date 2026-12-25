import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from polyctl import cli, lib as A

# What the Windows lane cannot check here, named where each test skips (#71).
SHARED_HOOKS_REFUSED = "on Windows polyctl refuses every hook write that needs --allow-shared-hooks"
POSIX_MODE = "POSIX executable mode is not a Windows hook property"


def _git(root, *args, env=None, check=True):
    return subprocess.run(
        ["git", *args],
        cwd=str(root),
        env=env,
        check=check,
        capture_output=True,
        text=True,
    )


def _args(action, allow=False):
    return SimpleNamespace(action=action, allow_shared_hooks=allow)


def _cfg(root):
    return {
        "root": str(root),
        "mailbox": "agent-mail",
        "reviews": "semantic-review",
        "implementer": {"adapter": "kiro", "session": "s1", "name": "kiro"},
    }


def _init_repo(path):
    path.mkdir(parents=True)
    _git(path, "init", "-q")
    _git(
        path,
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "init",
    )
    return path


def _enroll_project(root, commit=True):
    marker = Path(root) / cli.PROJECT_MARKER
    marker.write_bytes(cli.PROJECT_MARKER_BYTES)
    _git(root, "add", cli.PROJECT_MARKER)
    staged = _git(
        root, "diff", "--cached", "--quiet", "--", cli.PROJECT_MARKER,
        check=False,
    ).returncode != 0
    if commit and staged:
        _git(
            root,
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "-q",
            "-m",
            "enroll polyctl",
        )
    return marker


def _commit_marker_absence(root):
    if _git(
        root, "ls-files", "--error-unmatch", "--", cli.PROJECT_MARKER,
        check=False,
    ).returncode != 0:
        return
    _git(root, "rm", "-q", "--", cli.PROJECT_MARKER)
    _git(
        root,
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "commit",
        "-q",
        "-m",
        "fixture without polyctl marker",
    )


def _init_args(**overrides):
    values = {
        "name": None,
        "profile": None,
        "implementer": None,
        "model": None,
        "effort": None,
        "reviewer_model": None,
        "agent": None,
        "no_mcp": True,
        "rules": False,
        "watchdog": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _active(inv, role):
    return next(t for t in inv["targets"] if t["active"] and t["role"] == role)


def _strip_colour(text):
    return re.sub(r"\033\[[0-9;]*m", "", text)


def _make_current_polyctl_available(monkeypatch, tmp_path, body=None):
    """Put a deterministic `polyctl` command on the hook's PATH.

    The subprocess must import this worktree's source, not whichever editable polyctl
    happens to be installed on the machine running the tests.
    """
    bindir = tmp_path / "probe-bin"
    bindir.mkdir(exist_ok=True)
    executable = bindir / "polyctl"
    if body is None:
        source = os.path.dirname(os.path.dirname(os.path.abspath(cli.__file__)))
        python = sys.executable.replace("\\", "/")
        source = source.replace("\\", "/")
        body = (
            "#!/bin/sh\n"
            "export PYTHONDONTWRITEBYTECODE=1\n"
            f"export PYTHONPATH={shlex.quote(source)}\n"
            f"exec {shlex.quote(python)} -m polyctl.cli \"$@\"\n"
        )
    executable.write_text(body, encoding="utf-8")
    executable.chmod(0o755)
    monkeypatch.setenv(
        "PATH", str(bindir) + os.pathsep + os.environ.get("PATH", "")
    )
    return executable


def _git_snapshot(root):
    index = os.path.join(root, ".git", "index")
    return {
        "head": _git(root, "rev-parse", "HEAD").stdout,
        "status": _git(root, "status", "--porcelain=v1").stdout,
        "index": open(index, "rb").read() if os.path.exists(index) else None,
        "objects": _git(root, "count-objects", "-v").stdout,
    }


def test_relative_hooks_path_uses_linked_worktree_top_not_private_git_dir(project, tmp_path):
    root = project["root"]
    linked = tmp_path / "linked"
    _git(root, "worktree", "add", "-q", "-b", "linked", str(linked))
    _git(root, "config", "core.hooksPath", ".githooks")

    inv = cli._polyctl_hook_inventory(str(linked))

    assert inv["error"] is None
    assert inv["active_dir"] == os.path.realpath(linked / ".githooks")
    assert inv["git_dir"].endswith(os.path.join("worktrees", "linked"))
    assert inv["active_dir"] != os.path.join(inv["git_dir"], "hooks")
    assert inv["directory_class"] == "project-local"
    assert cli._polyctl_hook_paths(str(linked))["pre-commit"] == os.path.join(
        os.path.realpath(linked / ".githooks"), "pre-commit"
    )


def test_unconfigured_linked_worktrees_share_common_hooks(project, tmp_path):
    root = project["root"]
    linked = tmp_path / "linked"
    _git(root, "worktree", "add", "-q", "-b", "linked", str(linked))

    inv = cli._polyctl_hook_inventory(root)

    assert inv["error"] is None
    assert inv["active_dir"] == os.path.realpath(os.path.join(root, ".git", "hooks"))
    assert inv["directory_class"] == "shared"
    assert len([w for w in inv["worktrees"] if w["status"] == "reachable"]) == 2


@pytest.mark.skipif(os.name == "nt", reason=SHARED_HOOKS_REFUSED)
def test_absolute_external_hooks_path_needs_explicit_authorization(project, tmp_path):
    root = project["root"]
    external = tmp_path / "external-hooks"
    _git(root, "config", "core.hooksPath", str(external))

    inv = cli._polyctl_hook_inventory(root)
    assert inv["directory_class"] == "external"
    assert cli.cmd_hooks(project, _args("install")) == 1
    assert not external.exists()

    assert cli.cmd_hooks(project, _args("install", allow=True)) == 0
    assert (external / "pre-commit").exists()
    assert (external / "pre-push").exists()
    assert str(os.path.realpath(os.path.join(root, ".git"))) in (
        external / "pre-commit"
    ).read_text(encoding="utf-8")


@pytest.mark.skipif(os.name == "nt", reason=SHARED_HOOKS_REFUSED)
def test_global_scope_requires_authorization_even_when_path_is_project_local(
    project, tmp_path, monkeypatch
):
    root = project["root"]
    home = tmp_path / "git-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    _git(root, "config", "--global", "core.hooksPath", ".global-hooks")

    inv = cli._polyctl_hook_inventory(root)

    assert inv["config"]["scope"] == "global"
    assert inv["globally_configured"] is True
    assert inv["directory_class"] == "project-local"
    assert cli.cmd_hooks(project, _args("install")) == 1
    assert not os.path.exists(os.path.join(root, ".global-hooks", "pre-commit"))
    assert cli.cmd_hooks(project, _args("install", allow=True)) == 0


def test_git_environment_poisoning_is_removed(project, tmp_path, monkeypatch):
    root = project["root"]
    poison = _init_repo(tmp_path / "poison")
    monkeypatch.setenv("GIT_DIR", os.path.join(poison, ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(poison))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.hooksPath")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(tmp_path / "poison-hooks"))
    monkeypatch.setenv("GIT_LITERAL_PATHSPECS", "0")

    inv = cli._polyctl_hook_inventory(root)

    assert inv["error"] is None
    assert inv["top"] == os.path.realpath(root)
    assert inv["config"]["set"] is False
    assert inv["active_dir"] == os.path.realpath(os.path.join(root, ".git", "hooks"))


def test_config_parser_is_nul_safe_and_set_empty_uses_git_path(project):
    root = project["root"]
    weird = "hooks\twith-tab"
    _git(root, "config", "core.hooksPath", weird)
    inv = cli._polyctl_hook_inventory(root)
    assert inv["config"]["value"] == weird
    assert inv["active_dir"] == os.path.realpath(os.path.join(root, weird))

    _git(root, "config", "core.hooksPath", "")
    inv = cli._polyctl_hook_inventory(root)
    config = inv["config"]
    assert config["set"] is True
    assert config["scope"] == "local"
    assert config["value"] == ""
    # Git owns origin spelling: versions may emit file:.git/config or an
    # absolute file:<top>/.git/config. The resolver preserves it verbatim.
    assert config["origin"].startswith("file:")
    assert config["origin"][5:] in {
        ".git/config",
        os.path.join(root, ".git", "config"),
    }
    assert inv["active_dir"] == os.path.realpath(root)


def test_bare_repository_with_attached_worktree_uses_common_hooks(tmp_path):
    seed = _init_repo(tmp_path / "seed")
    (seed / "seed.txt").write_text("seed\n", encoding="utf-8")
    _git(seed, "add", "seed.txt")
    _git(seed, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "seed")
    _git(seed, "branch", "-M", "main")
    bare = tmp_path / "repo.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(bare)], check=True)
    linked = tmp_path / "from-bare"
    _git(bare, "worktree", "add", "-q", str(linked), "main")

    inv = cli._polyctl_hook_inventory(str(linked))

    assert inv["error"] is None
    assert inv["common_dir"] == os.path.realpath(bare)
    assert inv["active_dir"] == os.path.realpath(bare / "hooks")
    assert any(w["bare"] for w in inv["worktrees"])
    assert inv["directory_class"] == "shared"


def test_locked_missing_worktree_is_conservative_and_stale_unlocked_is_ignored(
    project, tmp_path
):
    root = project["root"]
    locked = tmp_path / "locked"
    stale = tmp_path / "stale"
    _git(root, "worktree", "add", "-q", "-b", "locked", str(locked))
    _git(root, "worktree", "lock", str(locked))
    shutil.rmtree(locked)
    _git(root, "worktree", "add", "-q", "-b", "stale", str(stale))
    shutil.rmtree(stale)

    inv = cli._polyctl_hook_inventory(root)

    rows = {os.path.realpath(w["path"]): w for w in inv["worktrees"]}
    assert rows[os.path.realpath(locked)]["status"] == "locked"
    assert rows[os.path.realpath(stale)]["status"] == "stale"
    assert inv["directory_class"] == "shared"


def test_unknown_symlinked_admin_fails_closed(project):
    if not hasattr(os, "symlink"):
        pytest.skip("symlinks unavailable")
    root = project["root"]
    admins = os.path.join(root, ".git", "worktrees")
    os.makedirs(admins, exist_ok=True)
    os.symlink(os.path.join(root, ".git"), os.path.join(admins, "unknown"))

    inv = cli._polyctl_hook_inventory(root)

    assert inv["error"] is not None
    assert "unknown worktree admin" in inv["error"]


def test_tracked_missing_active_hook_is_never_recreated(project):
    root = project["root"]
    _git(root, "config", "core.hooksPath", ".githooks")
    hooks = os.path.join(root, ".githooks")
    os.makedirs(hooks)
    path = os.path.join(hooks, "pre-commit")
    with open(path, "wb") as fh:
        fh.write(b"#!/bin/sh\nexit 0\n")
    _git(root, "add", ".githooks/pre-commit")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "hook")
    os.remove(path)

    inv = cli._polyctl_hook_inventory(root)
    target = _active(inv, "pre-commit")
    assert target["static_state"] == "absent"
    assert target["track_state"] == "tracked"
    assert cli.cmd_hooks(project, _args("install")) == 1
    assert not os.path.exists(path)


def test_install_roles_are_independent_and_foreign_push_is_byte_identical(project):
    root = project["root"]
    _git(root, "config", "core.hooksPath", ".githooks")
    hooks = os.path.join(root, ".githooks")
    os.makedirs(hooks)
    pre_push = os.path.join(hooks, "pre-push")
    foreign = b"#!/bin/sh\necho custom\n"
    with open(pre_push, "wb") as fh:
        fh.write(foreign)

    assert cli.cmd_hooks(project, _args("install")) == 1

    pre_commit = os.path.join(hooks, "pre-commit")
    assert os.path.exists(pre_commit)
    assert root not in open(pre_commit, encoding="utf-8").read()
    assert open(pre_push, "rb").read() == foreign
    if os.name == "nt":
        pytest.skip(POSIX_MODE)
    assert os.stat(pre_commit).st_mode & 0o777 == 0o755


@pytest.mark.skipif(os.name == "nt", reason=SHARED_HOOKS_REFUSED)
def test_uninstall_authorization_is_command_wide_and_prevents_partial_local_delete(
    project, tmp_path
):
    root = project["root"]
    linked = tmp_path / "linked"
    _git(root, "worktree", "add", "-q", "-b", "linked", str(linked))
    _git(root, "config", "core.hooksPath", ".githooks")
    assert cli.cmd_hooks(project, _args("install")) == 0
    local_commit = os.path.join(root, ".githooks", "pre-commit")

    # Simulate a body left by the old <git-dir>/hooks resolver in the common dir.
    common = os.path.join(root, ".git", "hooks")
    legacy = os.path.join(common, "pre-commit")
    os.makedirs(common, exist_ok=True)
    with open(legacy, "w", encoding="utf-8") as fh:
        fh.write(cli.PRE_COMMIT_HOOK.format(polyctl="/x/polyctl", root=str(linked)))

    assert cli.cmd_hooks(project, _args("uninstall")) == 1
    assert os.path.exists(local_commit)
    assert os.path.exists(legacy)

    assert cli.cmd_hooks(project, _args("uninstall", allow=True)) == 0
    assert not os.path.exists(local_commit)
    assert not os.path.exists(legacy)


def test_dead_protected_repository_source_warns_but_does_not_block_remove(
    project, monkeypatch
):
    root = project["root"]
    _commit_marker_absence(root)
    source = os.path.join(root, ".githooks")
    os.makedirs(source)
    hook = os.path.join(source, "pre-commit")
    with open(hook, "wb") as fh:
        fh.write(cli._render_local_hook("pre-commit", "."))
    _git(root, "add", ".githooks/pre-commit")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "source-hook")

    # Remove takes the jobs off in its own process (SAFE-REMOVE): a machine holding none of this project's. Its
    # schedulers are not asked: a user systemd that does not answer counts its jobs as there (LEADS-INSTALL).
    monkeypatch.setattr(cli, "_installed_jobs", lambda key: [])
    assert cli.cmd_remove(project, SimpleNamespace(yes=True, allow_shared_hooks=False)) == 0
    assert not os.path.exists(os.path.join(root, ".polyctl"))
    assert os.path.exists(hook)


def test_protected_effective_legacy_aborts_remove_with_state_intact(project, monkeypatch):
    root = project["root"]
    _commit_marker_absence(root)
    _git(root, "config", "core.hooksPath", ".githooks")
    hooks = os.path.join(root, ".githooks")
    os.makedirs(hooks)
    hook = os.path.join(hooks, "pre-commit")
    with open(hook, "w", encoding="utf-8") as fh:
        # Quoted as polyctl quoted it: a Windows path's backslashes are shell escapes.
        fh.write(cli.PRE_COMMIT_HOOK.format(polyctl="/old/polyctl", root=shlex.quote(root)))
    _git(root, "add", ".githooks/pre-commit")
    # Git for Windows runs a hook whatever its mode, and this legacy one names a polyctl that is not there:
    # the fixture's own commit runs no hook, as it runs none where the file is not executable (#71).
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "--no-verify", "-qm", "legacy")

    assert cli.cmd_remove(project, SimpleNamespace(yes=True, allow_shared_hooks=False)) == 1
    assert os.path.isdir(os.path.join(root, ".polyctl"))
    assert os.path.exists(hook)


@pytest.mark.skipif(os.name == "nt", reason=SHARED_HOOKS_REFUSED)
def test_doctor_has_commit_problems_but_never_a_push_alarm(
    project, tmp_path, monkeypatch
):
    root = project["root"]
    keys = [key for key, _ in cli.doctor_problems(project)]
    assert "commit-hook" in keys
    assert not any("push-hook" in key for key in keys)

    _enroll_project(root)
    _make_current_polyctl_available(monkeypatch, tmp_path)
    linked = tmp_path / "linked"
    _git(root, "worktree", "add", "-q", "-b", "linked", str(linked))
    assert cli.cmd_hooks(project, _args("install", allow=True)) == 0
    keys = [key for key, _ in cli.doctor_problems(project)]
    assert "commit-hook" not in keys
    assert "commit-hook-routing-unverified" not in keys
    assert not any("push-hook" in key for key in keys)


def test_status_names_config_path_class_track_state_and_misplaced(
    project, capsys
):
    root = project["root"]
    _git(root, "config", "core.hooksPath", ".githooks")
    old = os.path.join(root, ".git", "hooks", "pre-commit")
    with open(old, "w", encoding="utf-8") as fh:
        # Quoted as polyctl quoted it: a Windows path's backslashes are shell escapes.
        fh.write(cli.PRE_COMMIT_HOOK.format(polyctl="/old/polyctl", root=shlex.quote(root)))

    assert cli.cmd_hooks(project, _args("status")) == 0
    output = _strip_colour(capsys.readouterr().out)
    assert "effective hooks:" in output
    assert "class: project-local" in output
    assert "core.hooksPath: local" in output
    assert "pre-commit: absent / untracked" in output
    assert "misplaced pre-commit: legacy (behavior unverified)" in output
    assert "potentially-effective" in output


@pytest.mark.parametrize("body_kind", ("v1", "v2"))
def test_user_extended_polyctl_hook_is_ambiguous_and_never_mutated(
    project, body_kind
):
    root = project["root"]
    path = os.path.join(root, ".git", "hooks", "pre-commit")
    if body_kind == "v1":
        body = cli.PRE_COMMIT_HOOK.format(polyctl="/old/polyctl", root=root).encode("utf-8")
    else:
        body = cli._render_local_hook("pre-commit", ".")
    extended = body.replace(
        b"exec ", b"./scripts/my-lint.sh || exit 1\nexec ", 1
    )
    with open(path, "wb") as fh:
        fh.write(extended)

    target = _active(cli._polyctl_hook_inventory(root), "pre-commit")
    assert target["static_state"] == "ambiguous-polyctl"
    assert target["eligible"] is False

    assert cli.cmd_hooks(project, _args("install")) == 1
    assert open(path, "rb").read() == extended
    assert cli.cmd_hooks(project, _args("uninstall")) == 1
    assert open(path, "rb").read() == extended


@pytest.mark.parametrize("body_kind", ("v1", "v2"))
def test_lf_shebang_with_crlf_body_is_ambiguous(project, body_kind):
    root = project["root"]
    path = os.path.join(root, ".git", "hooks", "pre-commit")
    if body_kind == "v1":
        body = cli.PRE_COMMIT_HOOK.format(polyctl="/old/polyctl", root=root).encode("utf-8")
    else:
        body = cli._render_local_hook("pre-commit", ".")
    shebang = b"#!/bin/sh\n"
    assert body.startswith(shebang)
    mixed = shebang + body[len(shebang):].replace(b"\n", b"\r\n")
    with open(path, "wb") as fh:
        fh.write(mixed)

    target = _active(cli._polyctl_hook_inventory(root), "pre-commit")
    assert target["static_state"] == "ambiguous-polyctl"
    assert target["eligible"] is False


@pytest.mark.parametrize(
    ("role", "template"),
    (
        ("pre-commit", cli.PRE_COMMIT_HOOK),
        ("pre-push", cli.PRE_PUSH_HOOK),
    ),
)
def test_shell_quoted_v1_generated_body_is_legacy(project, role, template):
    root = project["root"]
    path = os.path.join(root, ".git", "hooks", role)
    body = template.format(
        polyctl="'/opt/polyctl Tool/bin/polyctl'",
        root="'/tmp/My Projects/repo'",
    ).encode("utf-8")
    with open(path, "wb") as fh:
        fh.write(body)

    target = _active(cli._polyctl_hook_inventory(root), role)
    assert target["static_state"] == "legacy (behavior unverified)"
    assert target["eligible"] is True


def test_nul_in_scoped_candidate_is_ambiguous_without_resolver_failure(project):
    root = project["root"]
    path = os.path.join(root, ".git", "hooks", "pre-commit")
    body = cli._render_scoped_hook(
        "pre-commit", ".", os.path.join(root, ".git"), "shared"
    )
    corrupt = b"".join(
        b"expected=/private/tmp/fam\x00/.git\n"
        if line.startswith(b"expected=") else line
        for line in body.splitlines(keepends=True)
    )
    assert corrupt != body
    with open(path, "wb") as fh:
        fh.write(corrupt)

    assert cli._legacy_hook_role(corrupt) is None
    inv = cli._polyctl_hook_inventory(root)
    assert inv["error"] is None
    target = _active(inv, "pre-commit")
    assert target["static_state"] == "ambiguous-polyctl"
    assert target["eligible"] is False
    assert cli.cmd_hooks(project, _args("status")) == 0
    assert "commit-hook" in {key for key, _ in cli.doctor_problems(project)}


def test_static_classifier_handles_crlf_mixed_prior_undecodable_and_symlink(project):
    root = project["root"]
    body = cli._render_local_hook("pre-commit", ".")
    hooks = os.path.join(root, ".git", "hooks")
    path = os.path.join(hooks, "pre-commit")

    with open(path, "wb") as fh:
        fh.write(body.replace(b"\n", b"\r\n"))
    assert cli._polyctl_hook_inventory(root)["targets"][0]["static_state"] == "legacy (behavior unverified)"

    with open(path, "wb") as fh:
        fh.write(body.replace(b"\n", b"\r\n", 1))
    assert _active(cli._polyctl_hook_inventory(root), "pre-commit")["static_state"] in {
        "foreign",
        "ambiguous-polyctl",
    }

    prior = body.replace(
        b"initial_cwd=$(CDPATH= cd -- . && pwd -P)\n",
        b"initial_cwd=$PWD\n",
        1,
    )
    with open(path, "wb") as fh:
        fh.write(prior)
    assert _active(cli._polyctl_hook_inventory(root), "pre-commit")["static_state"] == \
        "legacy (behavior unverified)"

    with open(path, "wb") as fh:
        fh.write(b"\xff\xfe polyctl commit-check")
    assert _active(cli._polyctl_hook_inventory(root), "pre-commit")["static_state"] == "foreign"

    os.remove(path)
    if hasattr(os, "symlink"):
        os.symlink(os.path.join(root, "missing"), path)
        assert _active(cli._polyctl_hook_inventory(root), "pre-commit")["static_state"] == "foreign"


@pytest.mark.parametrize("failing_command", ("rev-parse", "ls-files"))
def test_hook_track_state_query_failures_are_indeterminate(
    project, monkeypatch, failing_command
):
    root = project["root"]
    path = os.path.join(root, ".git", "hooks", "pre-commit")
    with open(path, "wb") as fh:
        fh.write(cli._render_local_hook("pre-commit", "."))
    real_hook_git = cli._hook_git

    def failing_hook_git(cwd, *args, **kwargs):
        if args and args[0] == failing_command:
            raise cli._HookResolutionError("measured query failure")
        return real_hook_git(cwd, *args, **kwargs)

    monkeypatch.setattr(cli, "_hook_git", failing_hook_git)
    assert cli._hook_track_state(path) == "indeterminate"


def test_common_fallback_is_never_remove_inert_local(project):
    root = project["root"]
    path = os.path.join(root, ".git", "hooks", "pre-commit")
    with open(path, "wb") as fh:
        fh.write(cli._render_local_hook("pre-commit", "."))
    os.chmod(path, 0o755)                   # as install writes it: without the bit it is no current hook (LEADS-GATE)

    inv = cli._polyctl_hook_inventory(root)
    target = _active(inv, "pre-commit")
    assert target["static_state"] == "current-local (behavior unverified)"
    assert os.path.realpath(target["directory"]) == os.path.realpath(
        os.path.join(inv["common_dir"], "hooks")
    )
    assert cli._remove_inert_local(target, inv) is False

    protected = dict(target, protected=True, track_state="indeterminate", eligible=False)
    altered = dict(inv, targets=[
        protected if row is target else row for row in inv["targets"]
    ])
    safe, _, _ = cli._remove_hook_preflight(altered, allow=False)
    assert safe is False


def test_rendered_hooks_capture_physical_cwd(project):
    root = project["root"]
    bodies = (
        cli._render_local_hook("pre-commit", "."),
        cli._render_scoped_hook(
            "pre-commit", ".", os.path.join(root, ".git"), "shared"
        ),
    )
    for body in bodies:
        assert b"initial_cwd=$(CDPATH= cd -- . && pwd -P)\n" in body
        assert b"initial_cwd=$PWD\n" not in body


def test_repository_hook_contract_forces_lf_mode_and_preserves_custom_pre_push(tmp_path):
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    attrs = open(os.path.join(repo, ".gitattributes"), encoding="utf-8").read().splitlines()
    assert ".githooks/pre-commit text eol=lf" in attrs

    pre_commit = os.path.join(repo, ".githooks", "pre-commit")
    body = open(pre_commit, "rb").read()
    assert body == cli._render_local_hook("pre-commit", ".")
    assert b"\r\n" not in body and body.endswith(b"\n")
    mode = _git(repo, "ls-files", "-s", ".githooks/pre-commit").stdout.split()[0]
    assert mode == "100755"

    tracked_push = subprocess.run(
        ["git", "show", "HEAD:.githooks/pre-push"],
        cwd=repo,
        check=True,
        capture_output=True,
    ).stdout
    assert open(os.path.join(repo, ".githooks", "pre-push"), "rb").read() == tracked_push

    fixture = _init_repo(tmp_path / "source")
    (fixture / ".githooks").mkdir()
    (fixture / ".gitattributes").write_text(
        ".githooks/pre-commit text eol=lf\n", encoding="utf-8"
    )
    fixture_hook = fixture / ".githooks" / "pre-commit"
    fixture_hook.write_bytes(body)
    fixture_hook.chmod(0o755)
    _git(fixture, "add", ".gitattributes", ".githooks/pre-commit")
    _git(
        fixture,
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "commit",
        "-qm",
        "hook contract",
    )
    clone = tmp_path / "autocrlf"
    subprocess.run(
        ["git", "-c", "core.autocrlf=true", "clone", "-q", str(fixture), str(clone)],
        check=True,
    )
    assert b"\r\n" not in open(clone / ".githooks" / "pre-commit", "rb").read()
    if os.name == "nt":
        pytest.skip(POSIX_MODE)
    assert os.stat(pre_commit).st_mode & 0o777 == 0o755



def test_execution_probe_uses_git_hook_runner_without_repository_residue(
    project, tmp_path, monkeypatch
):
    root = project["root"]
    _enroll_project(root)
    _git(root, "config", "core.hooksPath", ".githooks")
    _make_current_polyctl_available(monkeypatch, tmp_path)
    assert cli.cmd_hooks(project, _args("install")) == 0

    inventory = cli._polyctl_hook_inventory(root)
    before = _git_snapshot(root)
    proof = cli._hook_execution_probe(inventory)
    after = _git_snapshot(root)

    assert proof == {
        "installed": True,
        "state": "installed",
        "detail": "Git executed pre-commit and polyctl refused the synthetic candidate",
        "exit": 1,
    }
    assert after == before
    assert not any(name.startswith(".polyctl-hook-probe-") for name in os.listdir(root))


@pytest.mark.parametrize(
    "missing",
    (
        "POLYCTL_HOOK_PROBE_NONCE",
        "POLYCTL_HOOK_PROBE_PATH",
        "POLYCTL_HOOK_PROBE_HEAD",
        "POLYCTL_HOOK_PROBE_INDEX",
    ),
)
def test_partial_hook_probe_environment_is_inert_for_live_commit_path(
    project, monkeypatch, capsys, missing
):
    index = os.path.abspath(os.path.join(project["root"], "probe-index"))
    values = {
        "POLYCTL_HOOK_PROBE_NONCE": "0" * 32,
        "POLYCTL_HOOK_PROBE_PATH": ".polyctl-hook-probe-" + "0" * 32,
        "POLYCTL_HOOK_PROBE_HEAD": "1" * 40,
        "POLYCTL_HOOK_PROBE_INDEX": index,
    }
    monkeypatch.setenv("GIT_INDEX_FILE", index)
    for name, value in values.items():
        if name == missing:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)

    assert cli._commit_hook_probe_response(project["root"]) is None
    assert capsys.readouterr().out == ""


def test_complete_hook_probe_binds_namespaced_index_to_git_index(
    project, monkeypatch, capsys
):
    root = project["root"]
    nonce = "0" * 32
    monkeypatch.setenv("POLYCTL_HOOK_PROBE_NONCE", nonce)
    monkeypatch.setenv("POLYCTL_HOOK_PROBE_PATH", ".polyctl-hook-probe-" + nonce)
    monkeypatch.setenv("POLYCTL_HOOK_PROBE_HEAD", "1" * 40)
    monkeypatch.setenv(
        "POLYCTL_HOOK_PROBE_INDEX", os.path.abspath(os.path.join(root, "probe-index"))
    )
    monkeypatch.setenv(
        "GIT_INDEX_FILE", os.path.abspath(os.path.join(root, "different-index"))
    )

    assert cli._commit_hook_probe_response(root) == 1
    output = _strip_colour(capsys.readouterr().out)
    assert "COMMIT REFUSED" in output
    assert "index does not match Git's active index" in output
    assert "POLYCTL-HOOK-PROBE-REFUSED" not in output


def test_installed_hook_resolves_relative_alternate_index_from_repository_root(
    project, tmp_path, monkeypatch
):
    root = Path(project["root"])
    _enroll_project(root)
    _git(root, "config", "core.hooksPath", ".githooks")
    _make_current_polyctl_available(monkeypatch, tmp_path)
    assert cli.cmd_hooks(project, _args("install")) == 0

    alternate = root / "relative-hook-index"
    setup_env = os.environ.copy()
    setup_env["GIT_INDEX_FILE"] = str(alternate)
    _git(root, "read-tree", "HEAD", env=setup_env)
    hook_env = os.environ.copy()
    hook_env["GIT_INDEX_FILE"] = alternate.name

    result = _git(root, "hook", "run", "pre-commit", env=hook_env, check=False)
    output = _strip_colour(result.stdout + result.stderr)

    assert result.returncode == 1
    assert "COMMIT REFUSED" in output
    assert "no staged candidate" in output
    assert "active index marker query failed" not in output


def test_status_doctor_and_init_report_the_same_execution_proof(
    project, tmp_path, monkeypatch, capsys
):
    root = project["root"]
    _enroll_project(root)
    _git(root, "config", "core.hooksPath", ".githooks")
    _make_current_polyctl_available(monkeypatch, tmp_path)
    assert cli.cmd_hooks(project, _args("install")) == 0
    capsys.readouterr()

    assert cli.cmd_hooks(project, _args("status")) == 0
    status = _strip_colour(capsys.readouterr().out)
    assert "pre-commit execution: installed (execution proved)" in status
    assert "commit-hook" not in {key for key, _ in cli.doctor_problems(project)}

    monkeypatch.setattr(cli.shutil, "which", lambda *args, **kwargs: None)
    cli.cmd_doctor(project, SimpleNamespace(check=False))
    doctor = _strip_colour(capsys.readouterr().out)
    assert re.search(r"^commit proof\s+installed \(execution proved\)$", doctor, re.M)

    args = _init_args()
    assert cli.cmd_init(project, args) == 0
    initialized = _strip_colour(capsys.readouterr().out)
    assert "commit hook installed (execution proved)" in initialized


def test_marker_preserving_exit_zero_and_misplaced_body_are_not_installed(
    project, capsys
):
    root = project["root"]
    _git(root, "config", "core.hooksPath", ".githooks")
    active_dir = os.path.join(root, ".githooks")
    os.makedirs(active_dir)
    active = os.path.join(active_dir, "pre-commit")
    body = cli._render_local_hook("pre-commit", ".")
    with open(active, "wb") as fh:
        fh.write(
            b"#!/bin/sh\n"
            b"# polyctl: polyctl-hook-v2 role=pre-commit binding=project-local\n"
            b"exit 0\n"
        )
    os.chmod(active, 0o755)

    assert cli.cmd_hooks(project, _args("status")) == 0
    rewritten = _strip_colour(capsys.readouterr().out)
    assert "pre-commit execution: not installed" in rewritten
    assert "installed (execution proved)" not in rewritten
    assert "commit-hook" in {key for key, _ in cli.doctor_problems(project)}

    os.remove(active)
    misplaced = os.path.join(root, ".git", "hooks", "pre-commit")
    with open(misplaced, "wb") as fh:
        fh.write(body)
    os.chmod(misplaced, 0o755)

    assert cli.cmd_hooks(project, _args("status")) == 0
    moved = _strip_colour(capsys.readouterr().out)
    assert "pre-commit: absent" in moved
    assert "pre-commit execution: not installed" in moved
    assert "misplaced pre-commit: current-local (behavior unverified)" in moved
    assert "commit-hook" in {key for key, _ in cli.doctor_problems(project)}


def test_nonzero_hook_without_nonce_bound_refusal_is_not_proof(
    project, tmp_path, monkeypatch
):
    root = project["root"]
    _enroll_project(root)
    _git(root, "config", "core.hooksPath", ".githooks")
    _make_current_polyctl_available(monkeypatch, tmp_path, "#!/bin/sh\nexit 1\n")
    hooks = os.path.join(root, ".githooks")
    os.makedirs(hooks)
    path = os.path.join(hooks, "pre-commit")
    with open(path, "wb") as fh:
        fh.write(cli._render_local_hook("pre-commit", "."))
    os.chmod(path, 0o755)

    proof = cli._hook_execution_probe(cli._polyctl_hook_inventory(root))

    assert proof["installed"] is False
    assert "without polyctl's nonce-bound refusal proof" in proof["detail"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable mode is not a Windows hook property")
def test_non_executable_current_body_is_not_installed(project, tmp_path, monkeypatch):
    root = project["root"]
    _enroll_project(root)
    _git(root, "config", "core.hooksPath", ".githooks")
    _make_current_polyctl_available(monkeypatch, tmp_path)
    hooks = os.path.join(root, ".githooks")
    os.makedirs(hooks)
    path = os.path.join(hooks, "pre-commit")
    with open(path, "wb") as fh:
        fh.write(cli._render_local_hook("pre-commit", "."))
    os.chmod(path, 0o644)

    proof = cli._hook_execution_probe(cli._polyctl_hook_inventory(root))

    assert proof["installed"] is False
    assert proof["exit"] != 0
    # Read as what install replaces before Git is asked to run it (LEADS-GATE).
    assert "legacy (not executable)" in proof["detail"]


@pytest.mark.skipif(os.name == "nt", reason=SHARED_HOOKS_REFUSED)
def test_shared_worktree_hook_is_installed_only_after_scoped_route_executes(
    project, tmp_path, monkeypatch
):
    root = project["root"]
    _enroll_project(root)
    linked = tmp_path / "linked-execution"
    _git(root, "worktree", "add", "-q", "-b", "linked-execution", str(linked))
    _make_current_polyctl_available(monkeypatch, tmp_path)

    assert cli.cmd_hooks(project, _args("install", allow=True)) == 0
    inventory = cli._polyctl_hook_inventory(root)
    target = _active(inventory, "pre-commit")
    proof = cli._hook_execution_probe(inventory)

    assert target["static_state"] == "current-scoped (behavior unverified)"
    assert proof["installed"] is True
    assert "commit-hook" not in {key for key, _ in cli.doctor_problems(project)}



def test_fresh_repository_and_incidental_polyctl_directory_skip_hook_silently(tmp_path):
    root = _init_repo(tmp_path / "plain")
    (root / ".polyctl" / "ledger").mkdir(parents=True)
    hooks = root / ".githooks"
    hooks.mkdir()
    hook = hooks / "pre-commit"
    hook.write_bytes(cli._render_local_hook("pre-commit", "."))
    hook.chmod(0o755)
    _git(root, "config", "core.hooksPath", ".githooks")

    state = cli._project_enrollment(str(root))
    result = _git(root, "hook", "run", "pre-commit", check=False)

    assert state["state"] == "uninitialized"
    assert cli.PROJECT_MARKER in state["detail"]
    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""


@pytest.mark.parametrize(
    ("payload", "expected"),
    (
        (None, "broken"),
        (b"", "broken"),
        (b"{", "broken"),
        (b"[]", "broken"),
        (b"{}", "broken"),
        (b'{"project":"fixture"}\n', "enrolled"),
    ),
)
def test_project_enrollment_golden_config_states(tmp_path, payload, expected):
    root = _init_repo(tmp_path / "state")
    (root / ".polyctl").mkdir()
    if payload is not None:
        (root / ".polyctl" / "config.json").write_bytes(payload)
    _enroll_project(root, commit=False)

    state = cli._project_enrollment(str(root))

    assert state["state"] == expected
    if expected == "broken":
        assert cli.PROJECT_MARKER in state["detail"]
        assert "polyctl project state is missing/unreadable" in state["detail"]
        assert cli.PROJECT_INIT_COMMAND in state["detail"]
    else:
        assert state["source"] == "index"


_CONFIG_LIMIT = 1_048_576


def _sized_config(size):
    prefix = b'{"project":"fixture"}'
    assert size >= len(prefix)
    return prefix + (b" " * (size - len(prefix)))


def _nested_config(depth):
    assert depth >= 1
    return b'{"value":' + (b"[" * (depth - 1)) + b"0" + (b"]" * (depth - 1)) + b"}"


@pytest.mark.parametrize(
    ("case", "payload", "accepted", "problem_fragment"),
    (
        ("exact-byte-limit", _sized_config(_CONFIG_LIMIT), True, None),
        ("one-byte-over", _sized_config(_CONFIG_LIMIT + 1), False, "1,048,576-byte limit"),
        ("exact-depth-limit", _nested_config(64), True, None),
        ("one-level-over", _nested_config(65), False, "64-level container depth"),
    ),
    ids=("exact-byte-limit", "one-byte-over", "exact-depth-limit", "one-level-over"),
)
def test_project_config_resource_boundaries_are_shared_by_load_and_enforcement(
    tmp_path, capsys, case, payload, accepted, problem_fragment
):
    root = _init_repo(tmp_path / case)
    (root / ".polyctl").mkdir()
    (root / ".polyctl" / "config.json").write_bytes(payload)
    _enroll_project(root, commit=False)

    loaded = A.load_config(str(root))
    problem = cli._project_config_problem(str(root))
    state = cli._project_enrollment(str(root))

    if accepted:
        assert problem is None
        assert "_config_problem" not in loaded
        if case == "exact-depth-limit":
            assert "value" in loaded
        else:
            assert loaded["project"] == "fixture"
        assert state["state"] == "enrolled"
    else:
        assert problem_fragment in problem
        assert loaded["_config_problem"] == problem
        assert state["state"] == "broken"
        assert problem_fragment in state["detail"]
        assert cli.cmd_commit_check(loaded, SimpleNamespace()) == 1
        assert problem_fragment in _strip_colour(capsys.readouterr().out)


@pytest.mark.parametrize("payload", (b"{", b"[]", b"{}"))
def test_invalid_project_config_has_one_non_raising_pre_dispatch_result(
    tmp_path, payload
):
    root = _init_repo(tmp_path / "invalid-config")
    (root / ".polyctl").mkdir()
    (root / ".polyctl" / "config.json").write_bytes(payload)

    loaded = A.load_config(str(root))
    problem = cli._project_config_problem(str(root))

    assert problem is not None
    assert loaded["_config_problem"] == problem


def test_first_adoption_carries_staged_marker_into_execution_probe(
    project, tmp_path, monkeypatch
):
    root = project["root"]
    _commit_marker_absence(root)
    _enroll_project(root, commit=False)
    _git(root, "config", "core.hooksPath", ".githooks")
    _make_current_polyctl_available(monkeypatch, tmp_path)
    assert cli.cmd_hooks(project, _args("install")) == 0

    state = cli._project_enrollment(root)
    proof = cli._hook_execution_probe(cli._polyctl_hook_inventory(root))

    assert state["state"] == "enrolled"
    assert state["source"] == "index"
    assert proof["installed"] is True


def test_staged_marker_deletion_remains_enrolled_through_head(
    project, tmp_path, monkeypatch
):
    root = project["root"]
    marker = _enroll_project(root)
    marker.unlink()
    _git(root, "add", "-u", "--", cli.PROJECT_MARKER)
    _git(root, "config", "core.hooksPath", ".githooks")
    _make_current_polyctl_available(monkeypatch, tmp_path)
    assert cli.cmd_hooks(project, _args("install")) == 0

    state = cli._project_enrollment(root)
    proof = cli._hook_execution_probe(cli._polyctl_hook_inventory(root))

    assert state["state"] == "enrolled"
    assert state["source"] == "head"
    assert proof["installed"] is True


def test_alternate_index_first_adoption_is_enrolled_and_probed(
    project, tmp_path, monkeypatch
):
    root = project["root"]
    _commit_marker_absence(root)
    marker = Path(root) / cli.PROJECT_MARKER
    marker.write_bytes(cli.PROJECT_MARKER_BYTES)
    alternate = tmp_path / "alternate-index"
    env = os.environ.copy()
    env["GIT_INDEX_FILE"] = str(alternate)
    _git(root, "read-tree", "HEAD", env=env)
    _git(root, "add", cli.PROJECT_MARKER, env=env)
    _git(root, "config", "core.hooksPath", ".githooks")
    _make_current_polyctl_available(monkeypatch, tmp_path)
    assert cli.cmd_hooks(project, _args("install")) == 0
    monkeypatch.setenv("GIT_INDEX_FILE", str(alternate))

    state = cli._project_enrollment(root)
    proof = cli._hook_execution_probe(cli._polyctl_hook_inventory(root))

    assert state["state"] == "enrolled"
    assert state["source"] == "index"
    assert proof["installed"] is True


def test_relative_alternate_index_resolves_from_repository_root(
    project, monkeypatch
):
    root = Path(project["root"])
    _commit_marker_absence(root)
    marker = root / cli.PROJECT_MARKER
    marker.write_bytes(cli.PROJECT_MARKER_BYTES)
    alternate = root / "relative-index"
    env = os.environ.copy()
    env["GIT_INDEX_FILE"] = str(alternate)
    _git(root, "read-tree", "HEAD", env=env)
    _git(root, "add", cli.PROJECT_MARKER, env=env)
    monkeypatch.setenv("GIT_INDEX_FILE", alternate.name)

    state = cli._project_enrollment(str(root))

    assert state["state"] == "enrolled"
    assert state["source"] == "index"
    assert state["index"]["oid"] == _git(
        root, "hash-object", cli.PROJECT_MARKER
    ).stdout.strip()


def test_empty_active_index_override_fails_closed(project, monkeypatch):
    root = project["root"]
    _enroll_project(root)
    monkeypatch.setenv("GIT_INDEX_FILE", "")

    state = cli._project_enrollment(root)

    assert state["state"] == "broken"
    assert "GIT_INDEX_FILE is set but empty" in state["detail"]


def test_wrong_staged_marker_cannot_disable_canonical_head(project):
    root = project["root"]
    marker = _enroll_project(root)
    marker.write_text("not-polyctl\n", encoding="utf-8")
    _git(root, "add", cli.PROJECT_MARKER)

    state = cli._project_enrollment(root)

    assert state["state"] == "broken"
    assert "active index marker bytes are not polyctl-project-v1" in state["detail"]


def test_linked_worktree_reads_canonical_head_marker(project, tmp_path):
    root = project["root"]
    _enroll_project(root)
    linked = tmp_path / "linked-marker"
    _git(root, "worktree", "add", "-q", "-b", "linked-marker", str(linked))
    (linked / ".polyctl").mkdir()
    (linked / ".polyctl" / "config.json").write_text(
        '{"project":"linked"}\n', encoding="utf-8"
    )

    state = cli._project_enrollment(str(linked))

    assert state["state"] == "enrolled"
    assert state["head"]["status"] == "canonical"


def test_public_clone_marker_without_state_refuses_with_init_remediation(
    tmp_path, capsys
):
    root = _init_repo(tmp_path / "public-clone")
    _enroll_project(root)
    cfg = _cfg(root)

    assert cli.cmd_commit_check(cfg, SimpleNamespace()) == 1
    output = _strip_colour(capsys.readouterr().out)

    assert cli.PROJECT_MARKER in output
    assert "polyctl project state is missing/unreadable" in output
    assert cli.PROJECT_INIT_COMMAND in output
    assert "unconfigured" not in output


def test_exact_v2_hook_is_legacy_and_upgrades_to_the_current_hook(project):
    root = project["root"]
    path = Path(root) / ".git" / "hooks" / "pre-commit"
    path.write_bytes(cli._render_v2_local_hook("pre-commit", "."))
    path.chmod(0o755)

    before = _active(cli._polyctl_hook_inventory(root), "pre-commit")
    assert before["static_state"] == "legacy (behavior unverified)"
    assert cli.cmd_hooks(project, _args("install")) == 0
    # In the git directory the body also names the polyctl that installed it (SAFE-REMOVE).
    assert path.read_bytes() == cli._render_local_hook("pre-commit", ".", cli._hook_fallback())
    assert b"polyctl-hook-v7" in path.read_bytes()


def test_init_writes_exact_unstaged_marker_and_refuses_wrong_reinit(
    tmp_path, capsys, monkeypatch
):
    root = _init_repo(tmp_path / "init-marker")
    cfg = _cfg(root)
    # This marker test does not exercise reviewer transport. AO59b makes that
    # transport fatal, so model the one successful probe result produced by an
    # exact nonce echo while leaving every marker assertion live.
    monkeypatch.setattr(
        cli,
        "_reviewer_probe",
        lambda probe_cfg, timeout=cli.REVIEW_PROBE_TIMEOUT: {
            "configured": True,
            "ok": True,
            "route": "fixture-reviewer",
            "binary": sys.executable,
            "version": "fixture",
            "reason": "exact nonce echoed",
            "kind": "success",
        },
    )

    assert cli.cmd_init(cfg, _init_args(profile="agy-codex")) == 0
    marker = root / cli.PROJECT_MARKER
    assert marker.read_bytes() == cli.PROJECT_MARKER_BYTES
    assert _git(
        root, "ls-files", "--error-unmatch", "--", cli.PROJECT_MARKER,
        check=False,
    ).returncode == 1
    manifest = (root / ".polyctl" / "init-manifest.json").read_text(encoding="utf-8")
    assert cli.PROJECT_MARKER in manifest

    marker.write_text("wrong-version\n", encoding="utf-8")
    capsys.readouterr()
    assert cli.cmd_init(cfg, _init_args(profile="agy-codex")) == 1
    output = _strip_colour(capsys.readouterr().out)
    assert cli.PROJECT_MARKER in output
    assert "polyctl project state is missing/unreadable" in output
    assert cli.PROJECT_INIT_COMMAND in output
    assert marker.read_text(encoding="utf-8") == "wrong-version\n"


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks unavailable")
@pytest.mark.parametrize("relative", (".polyctl/config.json", cli.PROJECT_MARKER))
def test_init_refuses_broken_symlink_state_without_replacing_it(
    tmp_path, capsys, relative
):
    root = _init_repo(tmp_path / ("broken-" + relative.replace("/", "-")))
    link = root / relative
    link.parent.mkdir(parents=True, exist_ok=True)
    missing = root / "missing-target"
    os.symlink(str(missing), str(link))

    assert cli.cmd_init(_cfg(root), _init_args(profile="agy-codex")) == 1
    output = _strip_colour(capsys.readouterr().out)

    assert link.is_symlink()
    target = os.readlink(link)
    if os.name == "nt" and target.startswith("\\\\?\\"):
        target = target[len("\\\\?\\"):]      # Windows reads an absolute target back with the prefix it stored (#71)
    assert target == str(missing)
    assert not missing.exists()
    assert "polyctl project state is missing/unreadable" in output
    assert cli.PROJECT_INIT_COMMAND in output


def test_remove_is_two_phase_and_keeps_state_until_marker_commit(
    project, monkeypatch, capsys
):
    root = project["root"]
    marker = _enroll_project(root)
    # Remove takes the jobs off in its own process (SAFE-REMOVE): a machine holding none of this project's. Its
    # schedulers are not asked: a user systemd that does not answer counts its jobs as there (LEADS-INSTALL).
    monkeypatch.setattr(cli, "_installed_jobs", lambda key: [])
    args = SimpleNamespace(yes=True, allow_shared_hooks=False)

    assert cli.cmd_remove(project, args) == 0
    phase_one = _strip_colour(capsys.readouterr().out)
    assert "phase 1/2" in phase_one
    assert not marker.exists()
    assert Path(root, ".polyctl", "config.json").exists()
    assert cli._project_enrollment(root)["state"] == "enrolled"

    _git(root, "add", "-u", "--", cli.PROJECT_MARKER)
    _git(
        root,
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "commit",
        "-q",
        "-m",
        "decommission polyctl marker",
    )
    assert cli._project_enrollment(root)["state"] == "uninitialized"

    assert cli.cmd_remove(project, args) == 0
    phase_two = _strip_colour(capsys.readouterr().out)
    assert "phase 2/2 complete" in phase_two
    assert not Path(root, ".polyctl").exists()




def test_complete_hook_probe_namespace_never_falls_through_to_live_commit(
    project, monkeypatch, capsys
):
    root = project["root"]
    nonce = "0" * 32
    index = os.path.abspath(os.path.join(root, ".git", "index"))
    head = _git(root, "rev-parse", "HEAD").stdout.strip()
    monkeypatch.setenv("POLYCTL_HOOK_PROBE_NONCE", nonce)
    monkeypatch.setenv("POLYCTL_HOOK_PROBE_PATH", ".polyctl-hook-probe-" + nonce)
    monkeypatch.setenv("POLYCTL_HOOK_PROBE_HEAD", head)
    monkeypatch.setenv("POLYCTL_HOOK_PROBE_INDEX", index)
    monkeypatch.setenv("GIT_INDEX_FILE", index)

    assert cli.cmd_commit_check(project, SimpleNamespace()) == 1
    output = _strip_colour(capsys.readouterr().out)

    assert "hook execution challenge does not match the synthetic index" in output
    assert "no recorded authority decision" not in output
    assert "POLYCTL-HOOK-PROBE-REFUSED" not in output


def test_direct_commit_check_resolves_relative_index_from_root_not_caller_cwd(
    project, tmp_path, monkeypatch, capsys
):
    root = Path(project["root"])
    _commit_marker_absence(root)
    marker = root / cli.PROJECT_MARKER
    marker.write_bytes(cli.PROJECT_MARKER_BYTES)
    alternate = root / "relative-direct-index"
    setup_env = os.environ.copy()
    setup_env["GIT_INDEX_FILE"] = str(alternate)
    _git(root, "read-tree", "HEAD", env=setup_env)
    _git(root, "add", cli.PROJECT_MARKER, env=setup_env)

    caller = tmp_path / "caller-cwd"
    caller.mkdir()
    monkeypatch.chdir(caller)
    monkeypatch.setenv("GIT_INDEX_FILE", alternate.name)

    assert cli.cmd_commit_check(project, SimpleNamespace()) == 1
    output = _strip_colour(capsys.readouterr().out)

    assert "no recorded authority decision" in output
    assert "active index marker query failed" not in output
    assert "polyctl project state is missing/unreadable" not in output


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks unavailable")
def test_project_config_reader_rejects_symlink_with_one_shared_problem(project):
    root = Path(project["root"])
    config = root / ".polyctl" / "config.json"
    target = root / "config-target.json"
    target.write_text('{"project":"target"}\n', encoding="utf-8")
    config.unlink()
    config.symlink_to(target)

    document = A.project_config_document(str(root))
    loaded = A.load_config(str(root))

    assert document["problem"] == ".polyctl/config.json is not a regular file"
    assert loaded["_config_problem"] == document["problem"]
    assert cli._project_config_problem(str(root)) == document["problem"]


def _legacy_project(tmp_path, monkeypatch, name="legacy"):
    """A project initialised before .polyctl-project existed: config, and no marker, ever."""
    import json
    root = _init_repo(tmp_path / name)
    (root / ".polyctl" / "ledger").mkdir(parents=True)
    cfg = {
        "project": name, "mailbox": "agent-mail", "reviews": "semantic-review",
        "implementer": {"adapter": "kiro", "session": "s1", "name": "kiro"},
        "architect": {"name": "fable", "argv": ["claude", "-p", "{prompt}"]},
    }
    (root / ".polyctl" / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    (root / ".polyctl" / "board.md").write_text(
        "# Board\n\n## running\n\n## blocked\n\n## queued\n\n## inbox\n\n## verified\n\n## done\n",
        encoding="utf-8",
    )
    (root / "agent-mail").mkdir()
    (root / "semantic-review").mkdir()
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setattr(A, "HOME", str(home))
    from polyctl import watchdog as W
    monkeypatch.setattr(W, "STATE_DIR", str(home / ".polyctl"))
    return root, dict(cfg, root=str(root))


def _legacy_absolute_hook(root):
    """The hook an early polyctl init wrote: exec polyctl commit-check, with no guard at all.

    The root is quoted as polyctl quoted it (PRE_COMMIT_HOOK). Written bare, a Windows root's backslashes are
    escapes to sh and to shlex alike, so the body was no hook any polyctl wrote there, and read as ambiguous.
    """
    path = Path(_git(root, "rev-parse", "--git-path", "hooks/pre-commit").stdout.strip())
    if not path.is_absolute():
        path = Path(root) / path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        b"#!/bin/sh\n"
        b"# polyctl: commit authority is bound to Git's exact active index.\n"
        + f"exec polyctl -C {shlex.quote(str(root))} commit-check\n".encode("utf-8")
    )
    path.chmod(0o755)
    return path


def test_project_set_up_before_the_marker_is_governed_by_its_config(tmp_path, monkeypatch, capsys):
    root, cfg = _legacy_project(tmp_path, monkeypatch)

    state = cli._project_enrollment(str(root))
    assert state["state"] == "legacy"
    assert cli.PROJECT_MARKER in state["detail"] and cli.PROJECT_ADOPT_COMMAND in state["detail"]

    (root / "product.txt").write_text("change\n", encoding="utf-8")
    _git(root, "add", "product.txt")
    capsys.readouterr()
    assert cli.cmd_commit_check(cfg, SimpleNamespace()) == 1
    out = _strip_colour(capsys.readouterr().out)
    assert "COMMIT REFUSED" in out
    assert "no recorded authority decision" in out
    assert cli.PROJECT_ADOPT_COMMAND in out


def test_adopting_the_marker_enrolls_a_legacy_project(tmp_path, monkeypatch):
    root, _ = _legacy_project(tmp_path, monkeypatch)

    _enroll_project(root, commit=False)
    state = cli._project_enrollment(str(root))

    assert state["state"] == "enrolled"
    assert state["source"] == "index"


def test_completed_removal_leaves_the_remaining_config_unenforced(tmp_path, monkeypatch):
    root, _ = _legacy_project(tmp_path, monkeypatch)
    _enroll_project(root, commit=True)
    _git(root, "rm", "-q", "--", cli.PROJECT_MARKER)
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "decommission polyctl marker")

    assert (root / ".polyctl" / "config.json").exists()
    assert cli._project_enrollment(str(root))["state"] == "uninitialized"


def test_legacy_project_with_unreadable_config_is_broken(tmp_path, monkeypatch, capsys):
    root, cfg = _legacy_project(tmp_path, monkeypatch)
    (root / ".polyctl" / "config.json").write_text("{", encoding="utf-8")

    state = cli._project_enrollment(str(root))
    assert state["state"] == "broken"
    assert "unreadable" in state["detail"]

    capsys.readouterr()
    assert cli.cmd_commit_check(cfg, SimpleNamespace()) == 1
    assert "COMMIT REFUSED" in _strip_colour(capsys.readouterr().out)


def test_hooks_install_refuses_to_replace_a_legacy_projects_hook(tmp_path, monkeypatch, capsys):
    root, cfg = _legacy_project(tmp_path, monkeypatch)
    hook = _legacy_absolute_hook(root)
    before = hook.read_bytes()

    capsys.readouterr()
    assert cli.cmd_hooks(cfg, _args("install")) == 1
    out = _strip_colour(capsys.readouterr().out)

    assert hook.read_bytes() == before
    assert "hooks install refused" in out
    assert cli.PROJECT_ADOPT_COMMAND in out


def test_doctor_advises_adopting_the_project_in_one_command(tmp_path, monkeypatch):
    root, cfg = _legacy_project(tmp_path, monkeypatch)
    _legacy_absolute_hook(root)

    problems = dict(cli.doctor_problems(cfg))

    assert "commit-hook" in problems
    assert cli.PROJECT_ADOPT_COMMAND in problems["commit-hook"]
    assert "restore tracked hooks with Git" not in problems["commit-hook"]
    assert "polyctl hooks install" not in problems["commit-hook"]


def test_init_in_repo_with_own_pre_commit_and_tracked_custom_pre_push_succeeds_and_reports_push_guard_off(
    tmp_path, monkeypatch, capsys
):
    root = _init_repo(tmp_path / "own-pre-push")
    _make_current_polyctl_available(monkeypatch, tmp_path)
    monkeypatch.setattr(
        cli,
        "_reviewer_probe",
        lambda probe_cfg, timeout=cli.REVIEW_PROBE_TIMEOUT: {
            "configured": True,
            "ok": True,
            "route": "fixture-reviewer",
            "binary": sys.executable,
            "version": "fixture",
            "reason": "exact nonce echoed",
            "kind": "success",
        },
    )
    hooks = root / ".githooks"
    hooks.mkdir()
    pre_commit = hooks / "pre-commit"
    pre_commit.write_bytes(cli._render_local_hook("pre-commit", "."))
    pre_commit.chmod(0o755)
    custom_push = b"#!/bin/sh\necho custom suite runner\n"
    pre_push = hooks / "pre-push"
    pre_push.write_bytes(custom_push)
    pre_push.chmod(0o755)
    (root / cli.PROJECT_MARKER).write_bytes(cli.PROJECT_MARKER_BYTES)
    _git(root, "add", ".githooks/pre-commit", ".githooks/pre-push", cli.PROJECT_MARKER)
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "track hooks")
    _git(root, "config", "core.hooksPath", ".githooks")

    capsys.readouterr()
    assert cli.cmd_init(_cfg(root), _init_args(profile="agy-codex")) == 0
    out = _strip_colour(capsys.readouterr().out)

    assert pre_push.read_bytes() == custom_push
    assert "commit hook installed (execution proved)" in out
    push_lines = [line.strip() for line in out.splitlines() if line.strip().startswith("push guard")]
    assert len(push_lines) == 1
    assert "off — push guard not installed here:" in push_lines[0]
    assert "foreign / tracked" in push_lines[0]
    assert "polyctl hooks install" in push_lines[0]

    loaded = dict(A.load_config(str(root)), root=str(root))
    facts = cli.status_facts(loaded)
    assert facts["push_guard"].startswith("off (") and "foreign / tracked" in facts["push_guard"]
    panel = _strip_colour(cli.render(loaded, facts=facts))
    assert "push guard  off (" in panel

    monkeypatch.setattr(cli.shutil, "which", lambda *args, **kwargs: None)
    monkeypatch.setattr(A, "colour_enabled", lambda stream=None: True)
    assert "commit-hook" not in dict(cli.doctor_problems(loaded))
    cli.cmd_doctor(loaded, SimpleNamespace(check=False))
    raw_doctor = capsys.readouterr().out
    doctor = _strip_colour(raw_doctor)
    assert re.search(r"^push guard\s+off \(.*foreign / tracked\)$", doctor, re.M)
    for line in raw_doctor.splitlines():
        if "push guard" in line or "push hook" in line:
            assert "\033[33m" not in line and "\033[31m" not in line and "\033[2m" in line

    # Init still refuses when pre-commit cannot be installed (tracked foreign pre-commit).
    bad_repo = _init_repo(tmp_path / "bad-pre-commit")
    bad_hooks = bad_repo / ".githooks"
    bad_hooks.mkdir()
    bad_commit = bad_hooks / "pre-commit"
    bad_commit.write_bytes(b"#!/bin/sh\necho custom pre-commit\n")
    bad_commit.chmod(0o755)
    _git(bad_repo, "config", "core.hooksPath", ".githooks")
    _git(bad_repo, "add", ".githooks/pre-commit")
    _git(bad_repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "track foreign pre-commit")

    capsys.readouterr()
    assert cli.cmd_init(_cfg(bad_repo), _init_args(profile="agy-codex")) == 1
    refused = _strip_colour(capsys.readouterr().out)
    assert "init refused: commit hooks cannot be installed" in refused
    assert "pre-commit hook at" in refused and "foreign / tracked" in refused


def test_init_in_project_with_existing_state_keeps_every_file_and_writes_only_what_is_missing(
    tmp_path, monkeypatch, capsys
):
    root = _init_repo(tmp_path / "hand-setup")
    _make_current_polyctl_available(monkeypatch, tmp_path)
    monkeypatch.setattr(
        cli,
        "_reviewer_probe",
        lambda probe_cfg, timeout=cli.REVIEW_PROBE_TIMEOUT: {
            "configured": True,
            "ok": True,
            "route": "gpt",
            "binary": sys.executable,
            "version": "fixture",
            "reason": "exact nonce echoed",
            "kind": "success",
        },
    )
    hooks = root / ".githooks"
    hooks.mkdir()
    (hooks / "pre-commit").write_bytes(cli._render_local_hook("pre-commit", "."))
    (hooks / "pre-commit").chmod(0o755)
    (hooks / "pre-push").write_bytes(b"#!/bin/sh\necho custom pre-push\n")
    (hooks / "pre-push").chmod(0o755)
    (root / cli.PROJECT_MARKER).write_bytes(cli.PROJECT_MARKER_BYTES)
    _git(root, "add", ".githooks/pre-commit", ".githooks/pre-push", cli.PROJECT_MARKER)
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "hooks and marker")
    _git(root, "config", "core.hooksPath", ".githooks")

    (root / ".polyctl" / "ledger").mkdir(parents=True)
    hand_config = (
        '{\n'
        '  "project": "hand-setup",\n'
        '  "round_budget": 4,\n'
        '  "actors": {\n'
        '    "opus": {"adapter": "claude-code", "model": "claude-opus-4-7", "session": "auto"},\n'
        '    "gpt": {"adapter": "codex", "model": "gpt-6.3-astra"}\n'
        '  },\n'
        '  "roles": {\n'
        '    "architect": "opus",\n'
        '    "implementer": "opus",\n'
        '    "reviewer": "gpt"\n'
        '  }\n'
        '}\n'
    ).encode("utf-8")
    existing_files = {
        ".polyctl-project": cli.PROJECT_MARKER_BYTES,
        ".polyctl/config.json": hand_config,
        ".polyctl/gates.json": b'{\n  "gates": {"pytest": {"run": "pytest -q", "expect": "exit_zero", "timeout": 60}},\n'
                               b'  "profiles": {"quick": ["pytest"], "full": ["pytest"]},\n'
                               b'  "default_profile": "quick"\n}\n',
        ".polyctl/board.md": b"# Board\n\n## running\n\n- [S1] custom slice\n\n## queued\n\n## done\n",
        ".polyctl/backlog.md": b"# Backlog\n\n- custom item\n",
        ".polyctl/authority.md": b"# Authority\n\n- custom rule\n",
        ".polyctl/ledger/authority.jsonl": b'{"granted": true, "token": "T-1"}\n',
        ".polyctl/ledger/decisions.jsonl": b'{"id": "D-1", "decision": "keep custom state"}\n',
    }
    for rel, payload in existing_files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)

    capsys.readouterr()
    assert cli.cmd_init(_cfg(root), _init_args(profile="agy-codex", agent="kiro")) == 0
    out = _strip_colour(capsys.readouterr().out)

    for rel, payload in existing_files.items():
        assert (root / rel).read_bytes() == payload, f"{rel} was modified"
        assert f"kept   {rel}" in out

    for rel in (
        ".polyctl/PLAYBOOK.md",
        ".kiro/steering/polyctl-playbook.md",
        ".kiro/steering/polyctl-coordination.md",
        ".polyctl/init-manifest.json",
    ):
        assert (root / rel).is_file(), f"{rel} was not written"
        assert re.search(rf"wrote\s+{re.escape(rel)}\b", out), f"{rel} not reported as wrote"

    # Second run keeps the newly written files and the manifest too.
    manifest_bytes = (root / ".polyctl" / "init-manifest.json").read_bytes()
    capsys.readouterr()
    assert cli.cmd_init(_cfg(root), _init_args(profile="agy-codex", agent="kiro")) == 0
    second_out = _strip_colour(capsys.readouterr().out)
    assert (root / ".polyctl" / "config.json").read_bytes() == hand_config
    assert (root / ".polyctl" / "init-manifest.json").read_bytes() == manifest_bytes
    assert "kept   .polyctl/init-manifest.json" in second_out


def test_init_in_a_clone_of_this_repository_leaves_gitignore_unchanged(
    tmp_path, monkeypatch, capsys
):
    repo = Path(__file__).resolve().parent.parent
    repo_gitignore = (repo / ".gitignore").read_bytes()
    assert cli.POLYCTL_GITIGNORE_MARK.encode("utf-8") not in repo_gitignore

    clone = _init_repo(tmp_path / "clone")
    (clone / ".gitignore").write_bytes(repo_gitignore)
    monkeypatch.setattr(
        cli,
        "_reviewer_probe",
        lambda probe_cfg, timeout=cli.REVIEW_PROBE_TIMEOUT: {
            "configured": True,
            "ok": True,
            "route": "fixture-reviewer",
            "binary": sys.executable,
            "version": "fixture",
            "reason": "exact nonce echoed",
            "kind": "success",
        },
    )

    assert cli.cmd_init(_cfg(clone), _init_args(profile="agy-codex", no_mcp=False)) == 0
    assert (clone / ".gitignore").read_bytes() == repo_gitignore
    assert cli.cmd_init(_cfg(clone), _init_args(profile="agy-codex", no_mcp=True)) == 0
    assert (clone / ".gitignore").read_bytes() == repo_gitignore
    _, keep, removed_count, unclaimed = cli._gitignore_without_polyctl(str(clone))
    assert removed_count == 0 and unclaimed == []
    assert "\n".join(keep).encode("utf-8") == repo_gitignore


def test_reinit_adds_missing_reviewer_or_architect_blocks_and_names_kept_and_added_roles(
    tmp_path, monkeypatch, capsys
):
    import json

    root = _init_repo(tmp_path / "reinit-roles")
    monkeypatch.setattr(
        cli,
        "_reviewer_probe",
        lambda probe_cfg, timeout=cli.REVIEW_PROBE_TIMEOUT: {
            "configured": True,
            "ok": True,
            "route": "fixture-reviewer",
            "binary": sys.executable,
            "version": "fixture",
            "reason": "exact nonce echoed",
            "kind": "success",
        },
    )

    assert (
        cli.cmd_init(
            _cfg(root),
            _init_args(profile=None, implementer="claude-code", review_tier="person"),
        )
        == 0
    )
    capsys.readouterr()
    first_cfg = json.loads((root / ".polyctl" / "config.json").read_text(encoding="utf-8"))
    assert "implementer" in first_cfg and "architect" in first_cfg
    assert "reviewer" not in first_cfg

    # Re-running init with --profile claude-codex adds the missing reviewer while keeping implementer and architect.
    assert cli.cmd_init(_cfg(root), _init_args(profile="claude-codex")) == 0
    reinit_out = _strip_colour(capsys.readouterr().out)
    second_cfg = json.loads((root / ".polyctl" / "config.json").read_text(encoding="utf-8"))
    assert second_cfg["implementer"] == first_cfg["implementer"]
    assert second_cfg["architect"] == first_cfg["architect"]
    assert "reviewer" in second_cfg
    assert "kept   .polyctl/config.json (implementer, architect)" in reinit_out
    assert "wrote  .polyctl/config.json (+reviewer)" in reinit_out

    # When architect is missing from an existing config, re-init adds architect and keeps implementer and reviewer.
    without_arch = dict(second_cfg)
    del without_arch["architect"]
    (root / ".polyctl" / "config.json").write_text(
        json.dumps(without_arch, indent=2) + "\n", encoding="utf-8"
    )
    assert cli.cmd_init(_cfg(root), _init_args(profile="claude-codex")) == 0
    arch_out = _strip_colour(capsys.readouterr().out)
    third_cfg = json.loads((root / ".polyctl" / "config.json").read_text(encoding="utf-8"))
    assert third_cfg["implementer"] == without_arch["implementer"]
    assert third_cfg["reviewer"] == without_arch["reviewer"]
    assert "architect" in third_cfg
    assert "kept   .polyctl/config.json (implementer, reviewer)" in arch_out
    assert "wrote  .polyctl/config.json (+architect)" in arch_out


def test_replaced_polyctl_pre_push_in_git_hooks_is_warned_as_changed_guard_not_own_pre_push(
    tmp_path, monkeypatch, capsys
):
    import json

    _make_current_polyctl_available(monkeypatch, tmp_path)
    monkeypatch.setattr(cli.shutil, "which", lambda *args, **kwargs: None)
    monkeypatch.setattr(A, "colour_enabled", lambda stream=None: True)
    monkeypatch.setattr(
        cli,
        "_reviewer_probe",
        lambda probe_cfg, timeout=cli.REVIEW_PROBE_TIMEOUT: {
            "configured": True,
            "ok": True,
            "route": "fixture-reviewer",
            "binary": sys.executable,
            "version": "fixture",
            "reason": "exact nonce echoed",
            "kind": "success",
        },
    )

    # 1. An enrolled project with its own untracked pre-push (including one enrolled before 5ff7be4)
    # re-inits and reports "a pre-push polyctl did not install: the push guard is off" in yellow, never dim,
    # and never records or reads `own_pre_push`.
    pre_repo = _init_repo(tmp_path / "pre-existing-untracked-push")
    pre_hook = pre_repo / ".git" / "hooks" / "pre-push"
    pre_hook.parent.mkdir(parents=True, exist_ok=True)
    custom_push = b"#!/bin/sh\necho pre-enrollment hook\n"
    pre_hook.write_bytes(custom_push)
    pre_hook.chmod(0o755)
    assert cli.cmd_init(_cfg(pre_repo), _init_args(profile="agy-codex")) == 0
    _git(pre_repo, "add", cli.PROJECT_MARKER)
    cli.cmd_hooks(_cfg(pre_repo), _args("install"))
    capsys.readouterr()
    assert pre_hook.read_bytes() == custom_push
    assert (pre_repo / ".git" / "hooks" / "pre-commit").is_file()
    assert cli._own_pre_push_target(cli._polyctl_hook_inventory(str(pre_repo))) is None

    # Simulate a pre-5ff7be4 enrollment record (no own_pre_push / pre_push fields) and an agent-planted
    # own_pre_push in .polyctl/init-manifest.json; re-init must still succeed and clean own_pre_push.
    enrolled_path, identity = A.enrollment_record_path(str(pre_repo))
    Path(enrolled_path).write_text(json.dumps({"repository": identity}) + "\n", encoding="utf-8")
    manifest_file = pre_repo / ".polyctl" / "init-manifest.json"
    manifest_data = json.loads(manifest_file.read_text(encoding="utf-8"))
    manifest_data["own_pre_push"] = [os.path.realpath(str(pre_hook))]
    manifest_file.write_text(json.dumps(manifest_data, indent=2) + "\n", encoding="utf-8")
    assert cli._own_pre_push_target(cli._polyctl_hook_inventory(str(pre_repo))) is None

    assert cli.cmd_init(_cfg(pre_repo), _init_args(profile="agy-codex")) == 0
    raw_reinit = capsys.readouterr().out
    reinit_out = _strip_colour(raw_reinit)
    assert "a pre-push polyctl did not install: the push guard is off" in reinit_out
    assert "move that hook aside, then `polyctl hooks install`" in reinit_out
    for line in raw_reinit.splitlines():
        if "push guard" in line:
            assert "\033[33m" in line and "\033[2m" not in line
    assert "own_pre_push" not in json.loads(manifest_file.read_text(encoding="utf-8"))
    assert "own_pre_push" not in (A.enrollment_record(str(pre_repo)) or {})

    pre_loaded = dict(A.load_config(str(pre_repo)), root=str(pre_repo))
    pre_facts = cli.status_facts(pre_loaded)
    assert "a pre-push polyctl did not install: the push guard is off" in pre_facts["push_guard"]
    raw_pre_panel = cli.render(pre_loaded, facts=pre_facts)
    for line in raw_pre_panel.splitlines():
        if "push guard" in line:
            assert "\033[33m" in line and "\033[2m" not in line

    cli.cmd_doctor(pre_loaded, SimpleNamespace(check=False))
    raw_pre_doctor = capsys.readouterr().out
    pre_doctor = _strip_colour(raw_pre_doctor)
    assert "a pre-push polyctl did not install: the push guard is off" in pre_doctor
    for line in raw_pre_doctor.splitlines():
        if "push guard" in line:
            assert "\033[33m" in line and "\033[2m" not in line

    # 2. A project where polyctl installed pre-push that an agent then overwrites with `exit 0`
    # and runs `polyctl hooks install` again is still reported as a replaced guard everywhere.
    repo = _init_repo(tmp_path / "tampered-push")
    assert cli.cmd_init(_cfg(repo), _init_args(profile="agy-codex")) == 0
    _git(repo, "add", cli.PROJECT_MARKER)
    assert cli.cmd_hooks(_cfg(repo), _args("install")) == 0
    capsys.readouterr()

    push_hook = repo / ".git" / "hooks" / "pre-push"
    assert b"polyctl-hook-v7" in push_hook.read_bytes()
    push_hook.write_bytes(b"#!/bin/sh\nexit 0\n")
    push_hook.chmod(0o755)
    # Even if an agent writes `own_pre_push` into `.polyctl/init-manifest.json` and runs `hooks install`,
    # polyctl ignores and strips `own_pre_push` and still reports that polyctl's pre-push was replaced.
    tampered_manifest = repo / ".polyctl" / "init-manifest.json"
    t_data = json.loads(tampered_manifest.read_text(encoding="utf-8"))
    t_data["own_pre_push"] = [os.path.realpath(str(push_hook))]
    tampered_manifest.write_text(json.dumps(t_data, indent=2) + "\n", encoding="utf-8")

    assert cli.cmd_hooks(_cfg(repo), _args("install")) == 1
    capsys.readouterr()
    assert "own_pre_push" not in json.loads(tampered_manifest.read_text(encoding="utf-8"))
    assert "own_pre_push" not in (A.enrollment_record(str(repo)) or {})

    assert cli._own_pre_push_target(cli._polyctl_hook_inventory(str(repo))) is None
    loaded = dict(A.load_config(str(repo)), root=str(repo))
    facts = cli.status_facts(loaded)
    assert "polyctl's pre-push was replaced: the push guard is off" in facts["push_guard"]
    assert "move that hook aside, then `polyctl hooks install`" in facts["push_guard"]
    raw_panel = cli.render(loaded, facts=facts)
    panel = _strip_colour(raw_panel)
    assert "polyctl's pre-push was replaced: the push guard is off" in panel
    for line in raw_panel.splitlines():
        if "push guard" in line:
            assert "\033[33m" in line and "\033[2m" not in line

    cli.cmd_doctor(loaded, SimpleNamespace(check=False))
    raw_doctor = capsys.readouterr().out
    doctor = _strip_colour(raw_doctor)
    assert "polyctl's pre-push was replaced: the push guard is off" in doctor
    assert re.search(
        r"^push hook\s+foreign / untracked\s+polyctl push-window hook unavailable$",
        doctor,
        re.M,
    )
    for line in raw_doctor.splitlines():
        if "push hook" in line or "push guard" in line:
            assert "\033[33m" in line and "\033[2m" not in line

    assert cli.cmd_init(loaded, _init_args(profile="agy-codex")) == 0
    raw_init = capsys.readouterr().out
    init_out = _strip_colour(raw_init)
    assert "polyctl's pre-push was replaced: the push guard is off" in init_out
    for line in raw_init.splitlines():
        if "push guard" in line:
            assert "\033[33m" in line and "\033[2m" not in line

    # Even if .git/polyctl-enrolled.json loses its pre_push field, .polyctl/init-manifest.json still names it.
    enrolled_file = repo / ".git" / A.ENROLLMENT_RECORD
    enrolled_doc = json.loads(enrolled_file.read_text(encoding="utf-8"))
    enrolled_doc.pop("pre_push", None)
    enrolled_file.write_text(json.dumps(enrolled_doc), encoding="utf-8")
    assert cli._own_pre_push_target(cli._polyctl_hook_inventory(str(repo))) is None


def test_overwritten_pre_push_reports_replaced_in_mcp_payload_and_status_json_alike(
    tmp_path, monkeypatch, capsys
):
    """MCP status_payload and `polyctl status --json` share the CLI status push_guard line (PUSH-GUARD-MCP)."""
    import json
    from polyctl import mcp

    _make_current_polyctl_available(monkeypatch, tmp_path)
    monkeypatch.setattr(cli.shutil, "which", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        cli,
        "_reviewer_probe",
        lambda probe_cfg, timeout=cli.REVIEW_PROBE_TIMEOUT: {
            "configured": True,
            "ok": True,
            "route": "fixture-reviewer",
            "binary": sys.executable,
            "version": "fixture",
            "reason": "exact nonce echoed",
            "kind": "success",
        },
    )

    repo = _init_repo(tmp_path / "mcp-replaced-push")
    assert cli.cmd_init(_cfg(repo), _init_args(profile="agy-codex")) == 0
    _git(repo, "add", cli.PROJECT_MARKER)
    assert cli.cmd_hooks(_cfg(repo), _args("install")) == 0
    capsys.readouterr()

    loaded = dict(A.load_config(str(repo)), root=str(repo))
    assert "push_guard" not in mcp.status_payload(loaded)

    push_hook = repo / ".git" / "hooks" / "pre-push"
    push_hook.write_bytes(b"#!/bin/sh\nexit 0\n")
    push_hook.chmod(0o755)

    cli.cmd_status(loaded, SimpleNamespace(messages=8, window=24.0, json=True))
    status_json = json.loads(capsys.readouterr().out)
    mcp_payload = mcp.status_payload(loaded)

    assert "polyctl's pre-push was replaced: the push guard is off" in status_json["push_guard"]
    assert "foreign / untracked" in status_json["push_guard"]
    assert "move that hook aside, then `polyctl hooks install`" in status_json["push_guard"]
    assert mcp_payload["push_guard"] == status_json["push_guard"]

    # A non-polyctl pre-push that polyctl never installed also gives the same line in MCP and status --json.
    untracked_repo = _init_repo(tmp_path / "mcp-uninstalled-push")
    untracked_hook = untracked_repo / ".git" / "hooks" / "pre-push"
    untracked_hook.parent.mkdir(parents=True, exist_ok=True)
    untracked_hook.write_bytes(b"#!/bin/sh\necho custom hook\n")
    untracked_hook.chmod(0o755)
    assert cli.cmd_init(_cfg(untracked_repo), _init_args(profile="agy-codex")) == 0
    capsys.readouterr()

    untracked_loaded = dict(A.load_config(str(untracked_repo)), root=str(untracked_repo))
    cli.cmd_status(untracked_loaded, SimpleNamespace(messages=8, window=24.0, json=True))
    untracked_json = json.loads(capsys.readouterr().out)
    untracked_mcp = mcp.status_payload(untracked_loaded)
    assert "a pre-push polyctl did not install: the push guard is off" in untracked_json["push_guard"]
    assert untracked_mcp["push_guard"] == untracked_json["push_guard"]


def test_tracked_ambiguous_polyctl_pre_push_under_core_hooks_path_is_not_own(
    tmp_path, monkeypatch, capsys
):
    """A tracked pre-push in the ambiguous-polyctl state under core.hooksPath is not the repository's own (PUSH-GUARD-MCP)."""
    from polyctl import mcp

    _make_current_polyctl_available(monkeypatch, tmp_path)
    monkeypatch.setattr(cli.shutil, "which", lambda *args, **kwargs: None)
    monkeypatch.setattr(A, "colour_enabled", lambda stream=None: True)
    monkeypatch.setattr(
        cli,
        "_reviewer_probe",
        lambda probe_cfg, timeout=cli.REVIEW_PROBE_TIMEOUT: {
            "configured": True,
            "ok": True,
            "route": "fixture-reviewer",
            "binary": sys.executable,
            "version": "fixture",
            "reason": "exact nonce echoed",
            "kind": "success",
        },
    )

    repo = _init_repo(tmp_path / "ambiguous-tracked-push")
    hooks = repo / ".githooks"
    hooks.mkdir()
    pre_commit = hooks / "pre-commit"
    pre_commit.write_bytes(cli._render_local_hook("pre-commit", "."))
    pre_commit.chmod(0o755)
    ambiguous_push = b"#!/bin/sh\npolyctl push check\n"
    pre_push = hooks / "pre-push"
    pre_push.write_bytes(ambiguous_push)
    pre_push.chmod(0o755)
    (repo / cli.PROJECT_MARKER).write_bytes(cli.PROJECT_MARKER_BYTES)
    _git(repo, "add", ".githooks/pre-commit", ".githooks/pre-push", cli.PROJECT_MARKER)
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "track ambiguous pre-push")
    _git(repo, "config", "core.hooksPath", ".githooks")

    inv = cli._polyctl_hook_inventory(str(repo))
    target = cli._active_hook_targets(inv)["pre-push"]
    assert target["static_state"] == "ambiguous-polyctl"
    assert target["track_state"] == "tracked"
    assert cli._own_pre_push_target(inv) is None

    assert cli.cmd_init(_cfg(repo), _init_args(profile="agy-codex")) == 0
    raw_init = capsys.readouterr().out
    init_out = _strip_colour(raw_init)
    assert "is the repository's own pre-push hook" not in init_out
    assert "a pre-push polyctl did not install: the push guard is off" in init_out
    assert "ambiguous-polyctl / tracked" in init_out
    for line in raw_init.splitlines():
        if "push guard" in line:
            assert "\033[33m" in line and "\033[2m" not in line

    loaded = dict(A.load_config(str(repo)), root=str(repo))
    facts = cli.status_facts(loaded)
    assert "is the repository's own pre-push hook" not in facts["push_guard"]
    assert "ambiguous-polyctl / tracked" in facts["push_guard"]
    assert mcp.status_payload(loaded)["push_guard"] == facts["push_guard"]

    cli.cmd_doctor(loaded, SimpleNamespace(check=False))
    raw_doctor = capsys.readouterr().out
    doctor = _strip_colour(raw_doctor)
    assert "is the repository's own pre-push hook" not in doctor
    assert re.search(
        r"^push hook\s+ambiguous-polyctl / tracked\s+polyctl push-window hook unavailable$",
        doctor,
        re.M,
    )
    for line in raw_doctor.splitlines():
        if "push hook" in line or "push guard" in line:
            assert "\033[33m" in line and "\033[2m" not in line
