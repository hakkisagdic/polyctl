"""Role inference must never hand out owner/admin from a name guess (FAB-998)."""
import json
import subprocess

import pytest

from polyctl import policy


def _init_repo(tmp_path, monkeypatch):
    monkeypatch.setenv("POLYCTL_LEDGER_CHECKPOINTS", str(tmp_path / "checkpoints.json"))
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test User"], check=True)
    (repo / ".polyctl" / "ledger").mkdir(parents=True)
    cfg = {"project": "test-policy-roles", "actors": {}, "roles": {}}
    (repo / ".polyctl" / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    (repo / "README.md").write_text("# test\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "initial"], check=True, capture_output=True)
    return repo


@pytest.mark.parametrize("actor,expected", [
    ("codex-admin", "implementer"),
    ("x-owner", "implementer"),
    ("pre-admin-tool", "implementer"),
    ("reviewer-owner", "reviewer"),
])
def test_privileged_roles_are_never_guessed(actor, expected):
    assert policy.resolve_actor_role({"bindings": {}}, actor) == expected


@pytest.mark.parametrize("actor,expected", [
    ("my-auditor", "auditor"),
    ("claude-reviewer", "reviewer"),
    ("qoder-implementer", "implementer"),
    ("architect-1", "architect"),
])
def test_non_privileged_roles_are_still_inferred(actor, expected):
    assert policy.resolve_actor_role({"bindings": {}}, actor) == expected


@pytest.mark.parametrize("actor,expected", [("admin", "admin"), ("owner", "owner"), ("ADMIN ", "admin")])
def test_exact_privileged_names_keep_their_role(actor, expected):
    assert policy.resolve_actor_role({"bindings": {}}, actor) == expected


def test_binding_wins_over_inference():
    assert policy.resolve_actor_role({"bindings": {"codex-admin": "reviewer"}}, "codex-admin") == "reviewer"


def test_unbound_admin_lookalike_has_no_policy_write(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path, monkeypatch)
    assert policy.check_permission(str(repo), "codex-admin", "policy:write")["ok"] is False
