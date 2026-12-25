# gate: kritik
"""`polyctl security-scan --sarif PATH`: a SARIF 2.1.0 file that holds no matched text, and changes nothing else (FAB-1159).

Every secret here is made at run time, so no file of this repository holds one.
"""
import json
import os
import subprocess
import sys
import urllib.parse

import pytest

import polyctl
from polyctl import cli, sarif, security as SEC

ANTHROPIC = "sk-ant-" + "Ab3" * 10
TCKN = "1" + "0" * 8 + "46"
# One value for each rule, as a file would hold it: (rule, the line, the text that must never be written).
SECRETS = [
    ("SEC-001", "{}", ANTHROPIC),
    ("SEC-002", "{}", "sk-proj-" + "Cd4" * 10),
    ("SEC-003", "{}", "AKIA" + "EF56" * 4),
    ("SEC-004", "{}", "ghp_" + "Gh7" * 12),
    ("SEC-005", "{}", "-----BEGIN RSA " + "PRIVATE KEY-----"),
    ("SEC-006", "{}", "xoxb-" + "12ab" * 6),
    ("SEC-007", "https://{}@db.example.com/x", "admin:" + "hunter" + "22"),
    ("SEC-008", "tckn = '{}'", TCKN),
    ("SEC-009", "{}", "AIza" + "Sy8" * 11 + "xy"),
    ("SEC-010", "{}", "npm_" + "Jk9" * 12),
    ("SEC-011", "{}", "hf_" + "Lm" * 17),
]


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


def _scan(root, *args):
    return cli.main(["-C", str(root), "security-scan", *args])


def _run(path):
    log = json.loads(path.read_text(encoding="utf-8"))
    assert log["version"] == "2.1.0" and log["$schema"].endswith("sarif-2.1.0.json") and len(log["runs"]) == 1
    return log["runs"][0]


def _report(*findings):
    made = dict(rule_id="SEC-001", severity="HIGH", title="A title", path="a.py", line=3, masked_match="***REDACTED***",
                fingerprint="sha256:0", remediation="Remove it.")
    return SEC.summarize_findings([dict(made, **finding) for finding in findings], target="paths")


def test_a_finding_is_one_result_with_its_rule_level_and_place(repo, tmp_path, capsys):
    (repo / "src").mkdir()
    (repo / "src" / "app one.py").write_text(f"x = 1\nKEY = '{ANTHROPIC}'\n", encoding="utf-8")
    out = tmp_path / "out.sarif"

    assert _scan(repo, "--paths", "src", "--sarif", str(out)) == 1

    assert "SECURITY SCAN BLOCKED" in capsys.readouterr().out
    run = _run(out)
    driver = run["tool"]["driver"]
    assert (driver["name"], driver["version"]) == ("polyctl", polyctl.__version__)
    assert [rule["id"] for rule in driver["rules"]] == [rule["id"] for rule in SEC.RULES]
    result, = run["results"]
    assert (result["ruleId"], result["level"]) == ("SEC-001", "error")
    place = result["locations"][0]["physicalLocation"]
    assert place == {"artifactLocation": {"uri": "src/app%20one.py"}, "region": {"startLine": 2}}
    finding, = SEC.scan_paths(str(repo), ["src"])["findings"]
    assert result["partialFingerprints"] == {"polyctl/v1": finding["fingerprint"]}
    assert all(finding[part] in result["message"]["text"] for part in ("title", "masked_match", "remediation"))


def test_every_severity_has_its_level():
    levels = [("BLOCKER", "error"), ("HIGH", "error"), ("MEDIUM", "warning"), ("LOW", "note")]

    results = sarif.to_sarif(_report(*({"severity": severity} for severity, _ in levels)))["runs"][0]["results"]

    assert [result["level"] for result in results] == [level for _, level in levels]


@pytest.mark.parametrize("rule_id, line, secret", SECRETS, ids=[rule_id for rule_id, _, _ in SECRETS])
def test_no_rule_s_match_is_in_the_file(repo, tmp_path, rule_id, line, secret):
    (repo / "leak.txt").write_text(line.format(secret) + "\n", encoding="utf-8")
    out = tmp_path / "out.sarif"

    assert _scan(repo, "--paths", ".", "--sarif", str(out)) == 1

    assert [result["ruleId"] for result in _run(out)["results"]] == [rule_id]
    assert secret not in out.read_text(encoding="utf-8")


@pytest.mark.parametrize("secret", [secret for _, _, secret in SECRETS], ids=[rule_id for rule_id, _, _ in SECRETS])
def test_a_file_named_after_what_it_holds_does_not_give_it_away(secret):
    """The scanner's own path is the name as it is; only a synthetic report has such names on every platform."""
    for path in (f"keys/{secret}@db.txt", f"backup_{secret}@db/x.txt", f"{secret}@db_old.csv"):
        written = json.dumps(sarif.to_sarif(_report({"path": path})))

        assert secret not in urllib.parse.unquote(written) and "REDACTED" in sarif._uri(path)


def test_a_redacted_path_is_not_in_the_fingerprint_either(repo, tmp_path):
    """The hash of a path that holds an identity number gives it back to whoever tries every number."""
    name = f"kimlik-{TCKN}.json"
    (repo / name).write_text(f"tckn: '{TCKN}'\n", encoding="utf-8")
    out, xml = tmp_path / "out.sarif", tmp_path / "out.xml"

    assert _scan(repo, "--paths", name, "--sarif", str(out), "--junit", str(xml)) == 1

    raw = SEC.fingerprint_secret(name, 1, "SEC-008", TCKN)
    shown = SEC.fingerprint_secret("kimlik-REDACTED.json", 1, "SEC-008", TCKN)
    for text in (out.read_text(encoding="utf-8"), xml.read_text(encoding="utf-8")):
        assert raw not in text and shown in text


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux file systems take a name that is not UTF-8")
def test_a_finding_in_a_file_whose_name_is_not_utf_8_is_reported(repo, tmp_path):
    with open(os.path.join(os.fsencode(repo), b"n\xe9.py"), "w", encoding="utf-8") as fh:
        fh.write(ANTHROPIC + "\n")

    report = SEC.scan_paths(str(repo), ["."])
    assert [f["rule_id"] for f in report["findings"]] == ["SEC-001"]
    sarif.write_sarif(report, tmp_path / "out.sarif")
    assert "n%E9.py" in (tmp_path / "out.sarif").read_text(encoding="utf-8")


def test_a_linked_folder_of_the_checkout_leads_no_report_out_of_it(repo, tmp_path, capsys, monkeypatch):
    (repo / "clean.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "elsewhere" / "deep").mkdir(parents=True)
    try:
        (repo / "reports").symlink_to(tmp_path / "elsewhere")
    except OSError:
        pytest.skip("no links can be made here")
    monkeypatch.chdir(repo)

    assert _scan(repo, "--paths", "clean.py", "--sarif", "reports/deep/out.sarif") == 1

    assert "reports is a link" in capsys.readouterr().out
    assert list((tmp_path / "elsewhere" / "deep").iterdir()) == []


def test_a_path_back_out_of_a_linked_folder_is_not_taken_for_this_directory(repo, tmp_path, capsys, monkeypatch):
    """`reports/..` is the folder above the link's target, and the look for links read it as the checkout itself."""
    (repo / "clean.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "real").mkdir()
    (tmp_path / "elsewhere" / "deep").mkdir(parents=True)
    try:
        (repo / "reports").symlink_to(tmp_path / "elsewhere" / "deep")
    except OSError:
        pytest.skip("no links can be made here")
    monkeypatch.chdir(repo)

    for path in ("reports/../q.sarif", "real/../reports/../q.sarif", str(repo / "reports" / ".." / "q.sarif")):
        assert _scan(repo, "--paths", "clean.py", "--sarif", path) == 1
        assert "reports is a link" in capsys.readouterr().out
    assert not (tmp_path / "elsewhere" / "q.sarif").exists() and not (repo / "q.sarif").exists()

    assert _scan(repo, "--paths", "clean.py", "--sarif", "real/../q.sarif") == 0 and (repo / "q.sarif").exists()


def test_the_secrets_above_cover_every_rule():
    assert [rule_id for rule_id, _, _ in SECRETS] == [rule["id"] for rule in SEC.RULES]


def test_an_ordinary_long_name_keeps_its_path():
    path = "docs/task-runner-configuration-and-its-helpers/2026-12-25/release_notes_for_everyone.md"

    assert sarif._uri(path) == path


@pytest.mark.skipif(os.name == "nt", reason="Windows has no such file names")
@pytest.mark.parametrize("name, uri", [(b"a:b#c?.py", "a%3Ab%23c%3F.py"), ("ö\n.py".encode("utf-8"), "%C3%B6%0A.py"),
                                       (b"back\\slash.py", "back%5Cslash.py"), (b"latin-\xe9.py", "latin-%E9.py")])
def test_a_name_that_is_no_uri_is_written_as_one(name, uri):
    assert sarif._uri(os.fsdecode(name)) == uri


def test_a_clean_scan_writes_a_log_with_no_results(repo, tmp_path, capsys):
    (repo / "clean.py").write_text("x = 1\n", encoding="utf-8")
    out = tmp_path / "out.sarif"

    assert _scan(repo, "--paths", "clean.py", "--sarif", str(out)) == 0

    assert "SECURITY SCAN PASS" in capsys.readouterr().out
    assert _run(out)["results"] == []


def test_the_staged_index_is_written_too(repo, tmp_path):
    (repo / "leak.py").write_text(f"a = 1\nb = '{ANTHROPIC}'\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "leak.py"], check=True)
    out = tmp_path / "out.sarif"

    assert _scan(repo, "--sarif", str(out)) == 1

    place, = [result["locations"][0]["physicalLocation"] for result in _run(out)["results"]]
    assert place == {"artifactLocation": {"uri": "leak.py"}, "region": {"startLine": 2}}


@pytest.mark.parametrize("asked, said", [("../outside", "refused path outside repository root"),
                                         ("missing.py", "path does not exist")])
def test_a_scan_that_failed_writes_no_file(repo, tmp_path, capsys, asked, said):
    (tmp_path / "outside").mkdir()
    out = tmp_path / "out.sarif"

    assert _scan(repo, "--paths", asked, "--sarif", str(out)) == 1

    assert said in capsys.readouterr().out and not out.exists()


@pytest.mark.parametrize("flag", ["--sarif", "--junit"])
def test_a_scan_that_failed_leaves_no_earlier_report_that_reads_as_its_own(repo, tmp_path, capsys, flag):
    (repo / "clean.py").write_text("x = 1\n", encoding="utf-8")
    out = tmp_path / "out.report"
    assert _scan(repo, "--paths", "clean.py", flag, str(out)) == 0 and out.exists()

    assert _scan(repo, "--paths", "missing.py", flag, str(out)) == 1

    assert not out.exists() and "earlier report" not in capsys.readouterr().out


def test_an_earlier_report_that_could_not_be_replaced_goes_too(repo, tmp_path, capsys, monkeypatch):
    (repo / "clean.py").write_text("x = 1\n", encoding="utf-8")
    out = tmp_path / "out.sarif"
    assert _scan(repo, "--paths", "clean.py", "--sarif", str(out)) == 0

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(sarif, "replace_file_durably", full)
    assert _scan(repo, "--paths", "clean.py", "--sarif", str(out)) == 1

    assert "No space left on device" in capsys.readouterr().out and not out.exists()


def test_what_a_failed_scan_may_not_delete_is_left_and_named(repo, tmp_path, capsys):
    kept, link = tmp_path / "kept", tmp_path / "out.sarif"
    kept.write_text("mine\n", encoding="utf-8")
    try:
        link.symlink_to(kept)
    except OSError:
        pytest.skip("no links can be made here")

    assert _scan(repo, "--paths", "missing.py", "--sarif", str(link)) == 1

    assert "sarif=an earlier report may still be there: " in capsys.readouterr().out
    assert link.is_symlink() and kept.read_text(encoding="utf-8") == "mine\n"


def test_a_file_that_cannot_be_written_is_one_line_and_exit_1(repo, tmp_path, capsys):
    (repo / "clean.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "file").write_text("", encoding="utf-8")

    for path in (tmp_path / "file" / "out.sarif", tmp_path):
        assert _scan(repo, "--paths", "clean.py", "--sarif", str(path)) == 1
        shown = capsys.readouterr()
        assert shown.out.startswith("SECURITY SCAN ERROR  sarif=") and shown.out.count("\n") == 1 and not shown.err

    assert _scan(repo, "--paths", "clean.py", "--json", "--sarif", str(tmp_path)) == 1
    shown = capsys.readouterr()
    assert json.loads(shown.out)["ok"] is True and shown.err.startswith("SECURITY SCAN ERROR  sarif=")


def test_findings_are_shown_when_the_file_cannot_be_written(repo, tmp_path, capsys):
    (repo / "leak.py").write_text(ANTHROPIC + "\n", encoding="utf-8")

    assert _scan(repo, "--paths", "leak.py", "--sarif", str(tmp_path)) == 1

    shown = capsys.readouterr().out
    assert "SECURITY SCAN ERROR  sarif=" in shown and "[BLOCKER] SEC-001 leak.py:1" in shown


def test_a_link_at_the_path_is_not_written_through_or_replaced(repo, tmp_path, capsys):
    (repo / "clean.py").write_text("x = 1\n", encoding="utf-8")
    kept, link = tmp_path / "kept", tmp_path / "out.sarif"
    kept.write_text("mine\n", encoding="utf-8")
    try:
        link.symlink_to(kept)
    except OSError:
        pytest.skip("no links can be made here")

    assert _scan(repo, "--paths", "clean.py", "--sarif", str(link)) == 1

    assert "not a regular file" in capsys.readouterr().out
    assert link.is_symlink() and kept.read_text(encoding="utf-8") == "mine\n"


def test_json_output_is_byte_for_byte_what_it_was(repo, tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("POLYCTL_SECURITY_SALT", raising=False)
    (repo / "leak.py").write_text(f"tckn = '{TCKN}'\n", encoding="utf-8")
    golden = """{
  "ok": false,
  "verdict": "BLOCKED",
  "target": "paths",
  "total_findings": 1,
  "counts": {
    "BLOCKER": 0,
    "HIGH": 1,
    "MEDIUM": 0,
    "LOW": 0
  },
  "findings": [
    {
      "rule_id": "SEC-008",
      "severity": "HIGH",
      "title": "Hardcoded PII / National Identity Number (TCKN)",
      "path": "leak.py",
      "line": 1,
      "masked_match": "***REDACTED***",
      "fingerprint": "sha256:18bcd82e68be29f3",
      "remediation": "Remove hardcoded national identity numbers (KVKK PII) from source files and use synthetic fixtures."
    }
  ],
  "scanned_files": 1,
  "skipped_files": 0,
  "truncated_files": 0
}
"""

    for extra in ((), ("--sarif", str(tmp_path / "out.sarif"))):
        assert _scan(repo, "--paths", "leak.py", "--json", *extra) == 1
        assert capsys.readouterr() == (golden, "")
