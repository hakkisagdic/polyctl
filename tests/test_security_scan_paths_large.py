# gate: kritik
"""Tests for streaming large-file scans and skipped/truncated reporting in scan_paths (FAB-1001)."""
import json
from types import SimpleNamespace

from polyctl import security as SEC


def test_large_file_over_2mb_finds_secret_at_end(tmp_path):
    synthetic_aws = "AKIA" + ("B" * 16)
    target = tmp_path / "large.txt"
    chunk_line = ("x" * 1000) + "\n"
    target.write_text((chunk_line * 2100) + synthetic_aws + "\n", encoding="utf-8")

    report = SEC.scan_paths(str(tmp_path), ["large.txt"])
    assert report["ok"] is False
    assert report["scanned_files"] == 1
    assert report["skipped_files"] == 0
    assert report["truncated_files"] == 0
    assert len(report["findings"]) == 1
    assert report["findings"][0]["rule_id"] == "SEC-003"
    assert report["findings"][0]["line"] == 2101
    assert synthetic_aws not in report["findings"][0]["masked_match"]


def test_binary_file_nul_in_first_8192_bytes_is_skipped(tmp_path):
    synthetic_aws = "AKIA" + ("B" * 16)
    target = tmp_path / "bin.dat"
    target.write_bytes((b"a" * 100) + b"\x00" + (b"b" * 100) + b"\n" + synthetic_aws.encode("utf-8"))

    report = SEC.scan_paths(str(tmp_path), ["bin.dat"])
    assert report["ok"] is True
    assert report["scanned_files"] == 0
    assert report["skipped_files"] == 1
    assert report["truncated_files"] == 0
    assert report["findings"] == []


def test_nul_only_after_8192_bytes_is_still_scanned(tmp_path):
    synthetic_aws = "AKIA" + ("B" * 16)
    target = tmp_path / "late_nul.txt"
    target.write_bytes((b"a" * 8192) + b"\x00\n" + synthetic_aws.encode("utf-8") + b"\n")

    report = SEC.scan_paths(str(tmp_path), ["late_nul.txt"])
    assert report["ok"] is False
    assert report["scanned_files"] == 1
    assert report["skipped_files"] == 0
    assert len(report["findings"]) == 1
    assert report["findings"][0]["rule_id"] == "SEC-003"
    assert report["findings"][0]["line"] == 2


def test_single_file_and_directory_paths_match(tmp_path):
    synthetic_aws = "AKIA" + ("B" * 16)
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "bin.dat").write_bytes(b"hdr\x00" + synthetic_aws.encode("utf-8"))
    (sub / "clean.txt").write_text("clean = True\n", encoding="utf-8")
    (sub / "leak.txt").write_text(f'key = "{synthetic_aws}"\n', encoding="utf-8")

    dir_report = SEC.scan_paths(str(tmp_path), ["sub"])
    files_report = SEC.scan_paths(str(tmp_path), ["sub/bin.dat", "sub/clean.txt", "sub/leak.txt"])
    assert dir_report == files_report
    assert dir_report["scanned_files"] == 2
    assert dir_report["skipped_files"] == 1
    assert dir_report["truncated_files"] == 0


def test_json_and_plain_output_include_skipped_and_truncated(tmp_path, capsys):
    (tmp_path / "clean.txt").write_text("ok = 1\n", encoding="utf-8")
    (tmp_path / "bin.dat").write_bytes(b"\x00binary")
    (tmp_path / "long.txt").write_text(("a" * (1024 * 1024 + 100)) + "\n", encoding="utf-8")
    cfg = {"root": str(tmp_path)}

    rc_json = SEC.cmd_security_scan(cfg, SimpleNamespace(paths=["clean.txt", "bin.dat"], json=True))
    assert rc_json == 0
    data = json.loads(capsys.readouterr().out)
    for key in ("ok", "verdict", "target", "total_findings", "counts", "findings", "scanned_files", "skipped_files", "truncated_files"):
        assert key in data
    assert data["scanned_files"] == 1
    assert data["skipped_files"] == 1
    assert data["truncated_files"] == 0

    rc_clean = SEC.cmd_security_scan(cfg, SimpleNamespace(paths=["clean.txt"], json=False))
    assert rc_clean == 0
    clean_out = capsys.readouterr().out
    assert "SECURITY SCAN PASS" in clean_out
    assert "skipped=" not in clean_out
    assert "truncated=" not in clean_out

    rc_skip = SEC.cmd_security_scan(cfg, SimpleNamespace(paths=["clean.txt", "bin.dat", "long.txt"], json=False))
    assert rc_skip == 0
    skip_out = capsys.readouterr().out
    assert "SECURITY SCAN PASS" in skip_out
    assert "skipped=1" in skip_out
    assert "truncated=1" in skip_out


def test_single_line_over_1mib_truncates_without_crashing(tmp_path):
    synthetic_aws = "AKIA" + ("B" * 16)
    clean_long = tmp_path / "clean_long.txt"
    clean_long.write_text("a" * (1024 * 1024 + 500), encoding="utf-8")
    r1 = SEC.scan_paths(str(tmp_path), ["clean_long.txt"])
    assert r1["ok"] is True
    assert r1["scanned_files"] == 1
    assert r1["skipped_files"] == 0
    assert r1["truncated_files"] == 1

    two_line = tmp_path / "two_line.txt"
    two_line.write_text(("a" * (1024 * 1024 + 500)) + "\n" + synthetic_aws + "\n", encoding="utf-8")
    r2 = SEC.scan_paths(str(tmp_path), ["two_line.txt"])
    assert r2["ok"] is False
    assert r2["scanned_files"] == 1
    assert r2["skipped_files"] == 0
    assert r2["truncated_files"] == 1
    assert len(r2["findings"]) == 1
    assert r2["findings"][0]["rule_id"] == "SEC-003"
    assert r2["findings"][0]["line"] == 2


def test_secret_spanning_1mib_chunk_boundary_is_found(tmp_path):
    synthetic_aws = "AKIA" + ("B" * 16)
    # 1048 lines * 1000 bytes = 1,048,000 bytes; 566 chars on line 1049 puts the 20-byte key across 1,048,576
    lines = (("x" * 999) + "\n") * 1048
    line_prefix = ("x" * 565) + " "
    target = tmp_path / "boundary.txt"
    target.write_text(lines + line_prefix + synthetic_aws + "\n", encoding="utf-8")

    report = SEC.scan_paths(str(tmp_path), ["boundary.txt"])
    assert report["ok"] is False
    assert report["scanned_files"] == 1
    assert report["truncated_files"] == 0
    assert len(report["findings"]) == 1
    assert report["findings"][0]["rule_id"] == "SEC-003"
    assert report["findings"][0]["line"] == 1049
