"""Dead code and environment-default hygiene (FAB-2004).

`busy()` decided its idle state with an `if`-`else` whose two sides said the same thing, so the
meta file's status was read for nothing: the age is the reliable half, as the kiro adapter itself
says. And `maybe_meter_cmd` read its token env vars with an int default where a str belongs, the
`or 0` already covering an empty value. The two AST tests hold both patterns out; the two
behaviour tests pin what the cleanup must not change.
"""
import ast
import json
import os
import pathlib
import time
import types

from polyctl import billing as B
from polyctl import lib as A

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "polyctl"
ENV_READS = {"os.environ.get", "os.getenv", "environ.get", "getenv"}


def _trees():
    for path in sorted(SRC.rglob("*.py")):
        yield path, ast.parse(path.read_text(encoding="utf-8"))


def _where(path, node):
    return f"{path.relative_to(ROOT)}:{node.lineno}"


def test_no_conditional_expression_has_the_same_value_on_both_sides():
    same = [_where(path, node) for path, tree in _trees() for node in ast.walk(tree)
            if isinstance(node, ast.IfExp) and ast.dump(node.body) == ast.dump(node.orelse)]
    assert same == []


def test_no_environment_read_has_a_default_that_is_not_a_string():
    bad = []
    for path, tree in _trees():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or len(node.args) < 2:
                continue
            if ast.unparse(node.func) not in ENV_READS:
                continue
            default = node.args[1]
            if (isinstance(default, ast.Constant) and default.value is not None
                    and not isinstance(default.value, str)):
                bad.append(_where(path, node))
    assert bad == []


def _busy_with(monkeypatch, tmp_path, meta):
    msgs = tmp_path / "m.jsonl"
    msgs.write_text("{}\n", encoding="utf-8")
    when = time.time() - 1000
    os.utime(msgs, (when, when))
    meta_path = tmp_path / "s.json"
    if meta is not None:
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
    monkeypatch.setattr(
        A, "session_paths",
        lambda cfg: (str(msgs), str(meta_path) if meta is not None else None))
    return A.busy({"root": str(tmp_path)}, A.load_adapter("kiro"))


def test_a_stale_session_is_idle_whatever_its_status_says(monkeypatch, tmp_path):
    for meta in ({"status": "in_progress", "description": "parser slice"},
                 {"status": "done", "description": "parser slice"}):
        state, age, desc = _busy_with(monkeypatch, tmp_path, meta)
        assert state == "idle"
        assert age >= 1000
        assert desc == "parser slice"

    state, age, desc = _busy_with(monkeypatch, tmp_path, ["not", "a", "dict"])
    assert state == "idle"
    assert age >= 1000
    assert desc == ""

    state, age, desc = _busy_with(monkeypatch, tmp_path, None)
    assert state == "idle"
    assert age >= 1000
    assert desc == ""


def test_metered_token_counts_read_unset_empty_and_set_env_the_same_way(monkeypatch, tmp_path):
    (tmp_path / ".polyctl" / "billing").mkdir(parents=True)
    monkeypatch.setattr(B, "check_budget_gate", lambda root: (True, {"reasons": []}))
    seen = []
    monkeypatch.setattr(
        B, "record_usage",
        lambda root, kind, **kw: seen.append((kw["prompt_tokens"], kw["completion_tokens"])))
    monkeypatch.setenv("POLYCTL_METER_COMPLETION_TOKENS", "3")
    monkeypatch.delenv("POLYCTL_METER_COST_USD", raising=False)
    args = types.SimpleNamespace(cmd="review")
    run_fn = lambda: 7

    for value, expected in ((None, (0, 3)), ("", (0, 3)), ("12", (12, 3))):
        seen.clear()
        if value is None:
            monkeypatch.delenv("POLYCTL_METER_PROMPT_TOKENS", raising=False)
        else:
            monkeypatch.setenv("POLYCTL_METER_PROMPT_TOKENS", value)
        assert B.maybe_meter_cmd(str(tmp_path), args, run_fn) == 7
        assert seen == [expected]
