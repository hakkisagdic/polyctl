# gate: kritik
"""`polyctl security-scan --junit PATH`: JUnit XML any parser reads, with no matched text in it (FAB-1160)."""
import html
import json
import os
import xml.etree.ElementTree as ET

import pytest

from polyctl import sarif
from tests.test_sarif import ANTHROPIC, SECRETS, _report, _scan, repo  # noqa: F401  (repo is a fixture)


def _suite(path):
    suite = ET.parse(str(path)).getroot()
    assert (suite.tag, suite.get("name")) == ("testsuite", "polyctl-security-scan")
    assert int(suite.get("tests")) == len(suite.findall("testcase"))
    assert int(suite.get("failures")) == len(suite.findall("testcase/failure"))
    return suite


def test_a_finding_is_one_failed_case(repo, tmp_path, capsys):  # noqa: F811
    (repo / "app.py").write_text(f"x = 1\nKEY = '{ANTHROPIC}'\n", encoding="utf-8")
    out = tmp_path / "out.xml"

    assert _scan(repo, "--paths", "app.py", "--junit", str(out)) == 1

    assert "SECURITY SCAN BLOCKED" in capsys.readouterr().out
    suite = _suite(out)
    assert suite.get("failures") == "1"
    case, = suite
    failure, = case
    assert case.get("name") == "app.py:2" and failure.get("type") == "SEC-001"
    assert failure.get("message") == "Anthropic API Key (sk-a***REDACTED***)"


def test_a_clean_scan_is_one_case_that_passed(repo, tmp_path):  # noqa: F811
    (repo / "clean.py").write_text("x = 1\n", encoding="utf-8")
    out = tmp_path / "out.xml"

    assert _scan(repo, "--paths", "clean.py", "--junit", str(out)) == 0

    suite = _suite(out)
    assert suite.get("failures") == "0" and [len(case) for case in suite] == [0]


@pytest.mark.parametrize("rule_id, line, secret", SECRETS, ids=[rule_id for rule_id, _, _ in SECRETS])
def test_no_rule_s_match_is_in_the_file(repo, tmp_path, rule_id, line, secret):  # noqa: F811
    (repo / "leak.txt").write_text(line.format(secret) + "\n", encoding="utf-8")
    out = tmp_path / "out.xml"

    assert _scan(repo, "--paths", ".", "--junit", str(out)) == 1

    assert [failure.get("type") for failure in _suite(out).iter("failure")] == [rule_id]
    named = sarif.to_junit(_report({"path": f"backup_{secret}@db/{secret}@db_old.csv"})).decode("utf-8")
    assert all(secret not in html.unescape(text) for text in (out.read_text(encoding="utf-8"), named))


def test_a_name_xml_cannot_write_is_still_a_file_a_parser_reads(tmp_path):
    odd = "".join(map(chr, range(32))) + "\x7f\x85\udce9\ufffe\uffff<&>\"']]>\U0001f511.py"
    out = tmp_path / "out.xml"

    sarif.write_junit(_report({"path": odd}), str(out))

    name = _suite(out)[0].get("name")
    assert name.endswith("<&>\"']]>\U0001f511.py:3") and "\x01" not in name and "\ufffd" in name


@pytest.mark.skipif(os.name == "nt", reason="Windows has no such file names")
def test_a_scanned_file_with_a_control_character_in_its_name(repo, tmp_path):  # noqa: F811
    (repo / "a\x1b\x08b.py").write_text(ANTHROPIC + "\n", encoding="utf-8")
    out = tmp_path / "out.xml"

    assert _scan(repo, "--paths", ".", "--junit", str(out)) == 1

    assert _suite(out)[0].get("name") == "a\ufffd\ufffdb.py:1"


def test_a_scan_that_failed_writes_no_file(repo, tmp_path):  # noqa: F811
    out = tmp_path / "out.xml"

    assert _scan(repo, "--paths", "missing.py", "--junit", str(out)) == 1

    assert not out.exists()


def test_each_file_is_written_whatever_became_of_the_other(repo, tmp_path, capsys):  # noqa: F811
    (repo / "clean.py").write_text("x = 1\n", encoding="utf-8")
    log, xml = tmp_path / "out.sarif", tmp_path / "out.xml"

    assert _scan(repo, "--paths", "clean.py", "--sarif", str(log), "--junit", str(xml)) == 0
    assert json.loads(log.read_text(encoding="utf-8"))["version"] == "2.1.0" and _suite(xml) is not None
    xml.unlink()
    capsys.readouterr()

    assert _scan(repo, "--paths", "clean.py", "--sarif", str(tmp_path), "--junit", str(xml)) == 1
    assert capsys.readouterr().out.startswith("SECURITY SCAN ERROR  sarif=") and _suite(xml) is not None
    assert _scan(repo, "--paths", "clean.py", "--junit", str(tmp_path)) == 1
    assert capsys.readouterr().out.startswith("SECURITY SCAN ERROR  junit=")


def test_no_file_is_written_and_nothing_else_changes_without_the_option(repo, tmp_path, capsys):  # noqa: F811
    (repo / "leak.py").write_text(ANTHROPIC + "\n", encoding="utf-8")

    assert _scan(repo, "--paths", "leak.py", "--json") == 1
    plain, before = capsys.readouterr(), sorted(os.listdir(repo))
    assert _scan(repo, "--paths", "leak.py", "--json", "--junit", str(tmp_path / "out.xml")) == 1

    assert capsys.readouterr() == plain and sorted(os.listdir(repo)) == before and "out.xml" not in before
