"""Tests for Arsenal common record format v1 (`arsenal-kayit/1`), schema, `polyctl records`, and opt-in emission."""
import ast
import json
import os
import subprocess
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from polyctl import cli, lib as A, records
from tests.conftest import GIT, review_off

ROOT = Path(__file__).resolve().parent.parent
CANARY = "CANARY_VALUE_DO_NOT_LEAK_749201"


def _clear_record_env(monkeypatch):
    monkeypatch.delenv("ARSENAL_RECORDS_DIR", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)


def _configure_passing_gate(project):
    root = Path(project["root"])
    gates = {
        "gates": {
            "check": {
                "run": f"{sys.executable} -c \"print('ok')\"",
                "expect": "exit_zero",
                "timeout": 30,
            }
        },
        "profiles": {"quick": ["check"], "full": ["check"]},
        "default_profile": "quick",
    }
    (root / ".polyctl" / "gates.json").write_text(json.dumps(gates), encoding="utf-8")


def _stage_file(root, name="feature.py", content="VALUE = 1\n"):
    path = Path(root) / name
    path.write_text(content, encoding="utf-8")
    subprocess.run([GIT, "add", name], cwd=root, check=True)


def test_k1_validate_clean_and_broken_records(tmp_path, capsys):
    good = tmp_path / "good.jsonl"
    row_ok = records.make_record(
        "polyctl",
        "verify",
        True,
        slice="S1",
        gate="quick",
        detail="verify profile=quick exit=0",
    )
    row_null_ok = records.make_record("keysmith", "usage", None, quota="claude-main", cost_usd=0.05)
    good.write_text(
        json.dumps(row_ok) + "\n" + json.dumps(row_null_ok) + "\n",
        encoding="utf-8",
    )

    assert cli.main(["records", "validate", str(good)]) == 0
    out = capsys.readouterr()
    assert out.out == "" and out.err == ""

    # Directory validation on clean tree also returns 0
    rec_dir = tmp_path / "dir"
    (rec_dir / "polyctl").mkdir(parents=True)
    (rec_dir / "polyctl" / "2026-12-05.jsonl").write_text(json.dumps(row_ok) + "\n", encoding="utf-8")
    assert cli.main(["records", "validate", str(rec_dir)]) == 0
    capsys.readouterr()

    # Broken file: missing v (line 1), bad ts (line 2), unknown kind (line 3)
    bad = tmp_path / "bad.jsonl"
    no_v = dict(row_ok)
    del no_v["v"]
    bad_ts = dict(row_ok, ts="2026-02-30T12:00:00Z")
    bad_kind = dict(row_ok, kind="bogus_kind")
    bad.write_text(
        "\n".join([json.dumps(no_v), json.dumps(bad_ts), json.dumps(bad_kind)]) + "\n",
        encoding="utf-8",
    )

    code = cli.main(["records", "validate", str(bad)])
    captured = capsys.readouterr()
    assert code == 3
    lines = captured.out.splitlines()
    assert any(f"{bad}:1:" in line and "v" in line for line in lines)
    assert any(f"{bad}:2:" in line and "ts" in line for line in lines)
    assert any(f"{bad}:3:" in line and "kind" in line for line in lines)


def test_k1_validate_unreadable_or_missing_path_exits_2(tmp_path, capsys):
    missing = tmp_path / "does-not-exist.jsonl"
    code = cli.main(["records", "validate", str(missing)])
    captured = capsys.readouterr()
    assert code == 2
    assert str(missing) in captured.err


def test_k2_validate_never_leaks_broken_line_values(tmp_path, capsys):
    bad = tmp_path / "secret-bad.jsonl"
    base = records.make_record("polyctl", "verify", True)
    bad_ts = dict(base, ts=CANARY)
    bad_kind = dict(base, kind=CANARY, detail=CANARY)
    overlong_detail = dict(base, detail=CANARY + ("x" * 520))
    malformed_json = '{"v": "arsenal-kayit/1", "detail": "' + CANARY + '"'
    bad.write_text(
        "\n".join([
            json.dumps(bad_ts),
            json.dumps(bad_kind),
            json.dumps(overlong_detail),
            malformed_json,
        ]) + "\n",
        encoding="utf-8",
    )

    code_plain = cli.main(["records", "validate", str(bad)])
    plain = capsys.readouterr()
    assert code_plain == 3
    assert CANARY not in plain.out
    assert CANARY not in plain.err
    assert f"{bad}:1:" in plain.out
    assert f"{bad}:2:" in plain.out
    assert f"{bad}:3:" in plain.out
    assert f"{bad}:4:" in plain.out

    code_json = cli.main(["records", "validate", str(bad), "--json"])
    as_json = capsys.readouterr()
    assert code_json == 3
    assert CANARY not in as_json.out
    assert CANARY not in as_json.err
    parsed = json.loads(as_json.out)
    assert parsed["ok"] is False
    assert {item["line"] for item in parsed["findings"]} == {1, 2, 3, 4}


def test_k3_verify_writes_valid_record_only_when_records_root_exists(project, monkeypatch, capsys):
    _clear_record_env(monkeypatch)
    _configure_passing_gate(project)
    _stage_file(project["root"])

    home = Path(A.HOME)
    expected_root = home / ".local" / "state" / "arsenal" / "records"
    assert not expected_root.exists()

    # Without records root: verify succeeds and creates nothing under ~/.local/state/arsenal/records
    rc_without = cli.main(["-C", project["root"], "verify", "-p", "quick"])
    capsys.readouterr()
    assert rc_without == 0
    assert not expected_root.exists()
    assert not (home / ".local").exists()

    # With records root created: verify writes 1 valid record under polyctl/<YYYY-MM-DD>.jsonl
    expected_root.mkdir(parents=True)
    rc_with = cli.main(["-C", project["root"], "verify", "-p", "quick"])
    capsys.readouterr()
    assert rc_with == 0

    files = sorted((expected_root / "polyctl").glob("*.jsonl"))
    assert len(files) == 1
    rows = [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 1
    assert rows[0]["v"] == "arsenal-kayit/1"
    assert rows[0]["tool"] == "polyctl"
    assert rows[0]["kind"] == "verify"
    assert rows[0]["ok"] is True
    assert cli.main(["records", "validate", str(expected_root)]) == 0
    capsys.readouterr()


def test_k3_review_commit_ok_and_commit_emit_only_when_root_exists(project, monkeypatch, capsys):
    _clear_record_env(monkeypatch)
    cfg = review_off(project)
    root = cfg["root"]
    (Path(root) / ".polyctl" / "config.json").write_text(
        json.dumps({k: v for k, v in cfg.items() if k != "root"}),
        encoding="utf-8",
    )
    _configure_passing_gate(cfg)
    _stage_file(root, "work.py", "X = 42\n")

    records_dir = Path(A.HOME) / "custom-records"
    monkeypatch.setenv("ARSENAL_RECORDS_DIR", str(records_dir))

    # Root does not exist yet -> commit-ok writes nothing
    assert cli.cmd_commit_ok(cfg, cli.build_parser().parse_args(["commit-ok"])) == 1
    capsys.readouterr()
    assert not records_dir.exists()

    # Create records root and run verify, commit-ok, commit, and review
    records_dir.mkdir(parents=True)
    assert cli.cmd_verify(cfg, cli.build_parser().parse_args(["verify", "-p", "quick"])) == 0
    assert cli.cmd_commit_ok(cfg, cli.build_parser().parse_args(["commit-ok"])) == 0
    assert cli.cmd_commit(cfg, cli.build_parser().parse_args(["commit", "-m", "feat: commit with canary " + CANARY])) == 0
    # Run review (expected to fail/refuse or return nonzero without configured reviewer, still records attempt)
    review_rc = cli.cmd_review(cfg, cli.build_parser().parse_args(["review"]))
    assert isinstance(review_rc, int)
    capsys.readouterr()

    assert cli.main(["records", "validate", str(records_dir)]) == 0
    capsys.readouterr()

    files = sorted((records_dir / "polyctl").glob("*.jsonl"))
    assert len(files) == 1
    rows = [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines() if line.strip()]
    assert [row["kind"] for row in rows] == ["verify", "commit-ok", "commit", "review"]
    assert rows[0]["ok"] is True
    assert rows[1]["ok"] is True
    assert rows[2]["ok"] is True
    assert rows[2]["undo"] == "git reset --soft HEAD~1"
    # Commit message body / secret canary must never leak into records
    assert all(CANARY not in json.dumps(row) for row in rows)


def test_k4_records_tail_filters_and_json_output(tmp_path, monkeypatch, capsys):
    rec_dir = tmp_path / "records"
    monkeypatch.setenv("ARSENAL_RECORDS_DIR", str(rec_dir))
    (rec_dir / "polyctl").mkdir(parents=True)
    (rec_dir / "keysmith").mkdir(parents=True)

    now = datetime.now(timezone.utc)
    old_ts = (now - timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    new_ts = (now - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    newest_ts = (now - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")

    r_old = records.make_record("polyctl", "verify", False, ts=old_ts, detail="old verify")
    r_new = records.make_record("polyctl", "commit", True, ts=new_ts, detail="new commit")
    r_other = records.make_record("keysmith", "usage", True, ts=newest_ts, detail="other tool")

    (rec_dir / "polyctl" / f"{old_ts[:10]}.jsonl").write_text(json.dumps(r_old) + "\n", encoding="utf-8")
    with open(rec_dir / "polyctl" / f"{new_ts[:10]}.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(r_new) + "\n")
    (rec_dir / "keysmith" / f"{newest_ts[:10]}.jsonl").write_text(json.dumps(r_other) + "\n", encoding="utf-8")

    code = cli.main(["records", "tail", "--tool", "polyctl", "--json"])
    out = capsys.readouterr()
    assert code == 0
    lines = [line for line in out.out.splitlines() if line.strip()]
    assert len(lines) == 2
    parsed = [json.loads(line) for line in lines]
    assert all(row["tool"] == "polyctl" for row in parsed)
    assert [row["kind"] for row in parsed] == ["verify", "commit"]

    # --since 2h excludes the 5h-old record
    code_since = cli.main(["records", "tail", "--tool", "polyctl", "--since", "2h", "--json"])
    out_since = capsys.readouterr()
    assert code_since == 0
    since_rows = [json.loads(line) for line in out_since.out.splitlines() if line.strip()]
    assert len(since_rows) == 1
    assert since_rows[0]["kind"] == "commit"

    # Human-readable output with -n 1
    code_human = cli.main(["records", "tail", "-n", "1"])
    out_human = capsys.readouterr()
    assert code_human == 0
    assert len(out_human.out.splitlines()) == 1
    assert "keysmith" in out_human.out


@pytest.mark.parametrize("name, placeholder, other, section_heading, not_impl_note", [
    ("arsenal-records.md", "<tool>", "arsenal-records.tr.md", "## Single invocation form", "not yet implemented"),
    ("arsenal-records.tr.md", "<araç>", "arsenal-records.md", "## Tek çağırma biçimi", "henüz uygulanmadı"),
])
def test_k5_docs_arsenal_records_contains_glossary_and_storage_contract(
    name, placeholder, other, section_heading, not_impl_note
):
    doc_path = ROOT / "docs" / name
    assert doc_path.is_file()
    text = doc_path.read_text(encoding="utf-8")

    for term in ("item", "lane", "run", "slice", "gate", "ledger", "quota", "source", "card"):
        assert f"`{term}`" in text, f"glossary missing {term}"

    expected_storage = "${ARSENAL_RECORDS_DIR:-${XDG_STATE_HOME:-~/.local/state}/arsenal/records}/<tool>/<YYYY-MM-DD>.jsonl"
    assert expected_storage in text
    assert '"arsenal-kayit/1"' in text
    assert f"{placeholder} doctor --json" in text
    assert f"{placeholder} where --json" in text
    assert f"{placeholder} mcp" in text
    assert f"]({other})" in text, f"{name} does not link its other language"
    assert section_heading in text, f"{name} missing {section_heading}"
    section = text.split(section_heading, 1)[1].split("\n## ", 1)[0]
    assert not_impl_note in section, f"{name} {section_heading} missing {not_impl_note!r}"
    assert "where --json" in section
    assert "doctor --json" in section


@pytest.mark.parametrize("argv", [
    ["where"],
    ["doctor", "--json"],
])
def test_k5_unimplemented_contract_commands_rejected_by_cli(argv, capsys):
    """Guard the doc note: when `where` or `doctor --json` is implemented, update docs/arsenal-records*.md."""
    with pytest.raises(SystemExit) as excinfo:
        cli.main(argv)
    capsys.readouterr()
    assert excinfo.value.code == 2


def test_k6_stdlib_only_python39_syntax_and_packaged_schema(tmp_path, monkeypatch):
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "dependencies = []" in pyproject
    assert 'packages = ["src/polyctl"]' in pyproject

    src_path = ROOT / "src" / "polyctl" / "records.py"
    source = src_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(src_path), feature_version=(3, 9))
    assert tree is not None

    schema_path = ROOT / "src" / "polyctl" / "schemas" / "arsenal-kayit-1.schema.json"
    assert schema_path.is_file()
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    assert schema["properties"]["v"]["const"] == "arsenal-kayit/1"
    assert schema["properties"]["detail"]["maxLength"] == 500
    assert schema["additionalProperties"] is False

    # Verify wheel packaging includes schemas/arsenal-kayit-1.schema.json like skill/SKILL.md when hatchling is present
    from tests.test_after_rename import _build_backend

    backend = _build_backend(monkeypatch)
    if backend is not None:
        wheel_dir = tmp_path / "dist"
        wheel_dir.mkdir()
        wheel_name = backend.build_wheel(str(wheel_dir))
        with zipfile.ZipFile(wheel_dir / wheel_name) as archive:
            names = set(archive.namelist())
            assert "polyctl/skill/SKILL.md" in names
            assert "polyctl/schemas/arsenal-kayit-1.schema.json" in names


def _clear_all_arsenal_env(monkeypatch):
    _clear_record_env(monkeypatch)
    for key in ("ARSENAL_ITEM", "ARSENAL_LANE", "ARSENAL_RUN", "ARSENAL_SOURCE"):
        monkeypatch.delenv(key, raising=False)


def test_env_vars_are_redacted_and_home_stripped_in_emitted_records(project, tmp_path, monkeypatch, capsys):
    _clear_all_arsenal_env(monkeypatch)
    _configure_passing_gate(project)
    _stage_file(project["root"])

    fake_home = tmp_path / "home_x"
    fake_home.mkdir()
    records_dir = tmp_path / "arsenal-records"
    records_dir.mkdir()
    fake_token = "sk-" + ("a1b2c3" * 5)

    monkeypatch.setenv("ARSENAL_RECORDS_DIR", str(records_dir))
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("ARSENAL_RUN", fake_token)
    monkeypatch.setenv("ARSENAL_ITEM", f"{fake_home}/proj")
    monkeypatch.setenv("ARSENAL_LANE", "  lane-1  ")
    monkeypatch.setenv("ARSENAL_SOURCE", "ci")

    rc = cli.main(["-C", project["root"], "verify", "-p", "quick"])
    capsys.readouterr()
    assert rc == 0

    files = sorted((records_dir / "polyctl").glob("*.jsonl"))
    assert len(files) == 1
    lines = [line for line in files[0].read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 1
    assert fake_token not in lines[0]
    assert A.redact(fake_token) in lines[0]
    assert "[redacted]" in lines[0]
    assert str(fake_home) not in lines[0]

    row = json.loads(lines[0])
    assert row["kind"] == "verify"
    assert row["run"] == A.redact(fake_token)
    assert row["item"] == "~/proj"
    assert row["lane"] == "lane-1"
    assert row["source"] == "ci"

    assert cli.main(["records", "validate", str(records_dir)]) == 0
    capsys.readouterr()


def test_unset_arsenal_env_vars_keep_context_fields_null(project, tmp_path, monkeypatch, capsys):
    _clear_all_arsenal_env(monkeypatch)
    _configure_passing_gate(project)
    _stage_file(project["root"])

    records_dir = tmp_path / "arsenal-records"
    records_dir.mkdir()
    monkeypatch.setenv("ARSENAL_RECORDS_DIR", str(records_dir))

    rc = cli.main(["-C", project["root"], "verify", "-p", "quick"])
    capsys.readouterr()
    assert rc == 0

    files = sorted((records_dir / "polyctl").glob("*.jsonl"))
    assert len(files) == 1
    lines = [line for line in files[0].read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["item"] is None
    assert row["lane"] is None
    assert row["run"] is None
    assert row["source"] is None

    assert cli.main(["records", "validate", str(records_dir)]) == 0
    capsys.readouterr()


def test_opt_str_sanitizes_before_max_len_and_honors_schema_limits(tmp_path, monkeypatch):
    fake_home = tmp_path / "home_x"
    monkeypatch.setenv("HOME", str(fake_home))

    assert records._opt_str(None, 100) is None
    assert records._opt_str("  \t\n ", 100) is None
    assert records._opt_str(f"{fake_home}/proj", 200) == "~/proj"

    monkeypatch.setenv("HOME", f"{fake_home}/")
    assert records._opt_str(f"{fake_home}/proj", 200) == "~/proj"

    prefix = "word/" * 39
    fake_token = "sk-" + ("x9y8z7" * 5)
    res = records._opt_str(prefix + fake_token, 200)
    assert len(res) == 200
    assert fake_token[:10] not in res
    assert not res.endswith("...")
    assert res == (prefix + A.redact(fake_token))[:200]

    long_val = "w " * 120
    row = records.make_record(
        "polyctl",
        "verify",
        True,
        item=long_val,
        lane=long_val,
        run=long_val,
        slice=long_val,
        gate=long_val,
        source=long_val,
        quota=long_val,
    )
    assert len(row["item"]) <= 200
    assert len(row["run"]) <= 200
    for field in ("lane", "slice", "gate", "source", "quota"):
        assert len(row[field]) <= 100
    assert records.validate_record(row) == []


@pytest.mark.parametrize("name", ["arsenal-records.md", "arsenal-records.tr.md"])
def test_docs_arsenal_records_lists_context_env_vars(name):
    text = (ROOT / "docs" / name).read_text(encoding="utf-8")
    for var in ("ARSENAL_RECORDS_DIR", "ARSENAL_ITEM", "ARSENAL_LANE", "ARSENAL_RUN", "ARSENAL_SOURCE"):
        assert f"`{var}`" in text, f"{name} missing `{var}`"
