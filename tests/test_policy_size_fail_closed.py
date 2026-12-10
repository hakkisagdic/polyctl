"""A staged diff whose size cannot be measured must be denied, not passed (FAB-999)."""
import json
import subprocess

from polyctl import cli, policy


def _init_repo(tmp_path, monkeypatch):
    monkeypatch.setenv("POLYCTL_LEDGER_CHECKPOINTS", str(tmp_path / "checkpoints.json"))
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test User"], check=True)
    (repo / ".polyctl" / "ledger").mkdir(parents=True)
    cfg = {"project": "test-policy-size", "actors": {}, "roles": {}}
    (repo / ".polyctl" / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    (repo / "README.md").write_text("# test\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "initial"], check=True, capture_output=True)
    policy.update_policy_rules(str(repo), require_security_scan=False, require_budget_ok=False,
                               require_cross_family_review=False)
    return repo


def _boom(*_a, **_k):
    raise RuntimeError("secret /private/path detail")


def test_unmeasurable_size_is_denied(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(policy.A, "candidate_size", _boom)
    res = policy.evaluate_policy(str(repo), actor="architect")
    assert res["ok"] is False
    assert res["verdict"] == "DENY"
    assert any(v["rule"] == "max_product_lines" for v in res["violations"])
    assert res["product_lines"] is None
    text = json.dumps(res)
    assert "RuntimeError" in text
    assert "secret" not in text and "/private/path" not in text


def test_measurable_small_diff_still_allowed(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path, monkeypatch)
    (repo / "small.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "small.py"], check=True)
    res = policy.evaluate_policy(str(repo), actor="architect")
    assert res["ok"] is True and res["verdict"] == "ALLOW"
    assert isinstance(res["product_lines"], int)


def test_cmd_policy_check_returns_1_and_names_rule(tmp_path, monkeypatch, capsys):
    repo = _init_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(policy.A, "candidate_size", _boom)
    args = type("Args", (), {"action": "check", "actor": "architect", "permission": None, "json": False})()
    rc = policy.cmd_policy({"root": str(repo)}, args)
    assert rc == 1
    assert "max_product_lines" in capsys.readouterr().err
