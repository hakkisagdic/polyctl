# gate: kritik
"""Tests for polyctl.security.scan_diff header state, line numbering, and path parsing (FAB-1000)."""
from polyctl import security as SEC


def test_added_line_starting_with_double_plus_is_scanned_and_keeps_header_path():
    synthetic_anth = "sk-ant-api03-" + ("A" * 30)
    diff_text = (
        "diff --git a/x.txt b/x.txt\n"
        "--- a/x.txt\n"
        "+++ b/x.txt\n"
        "@@ -0,0 +1,2 @@\n"
        "+ok\n"
        f"+++ {synthetic_anth}\n"
    )
    findings = SEC.scan_diff(diff_text)
    assert len(findings) == 1
    finding = findings[0]
    assert finding["rule_id"] == "SEC-001"
    assert finding["line"] == 2
    assert finding["path"] == "x.txt"
    assert synthetic_anth not in finding["masked_match"]


def test_no_newline_marker_does_not_shift_line_number():
    synthetic_aws = "AKIA" + ("B" * 16)
    diff_text = (
        "diff --git a/a.txt b/a.txt\n"
        "--- a/a.txt\n"
        "+++ b/a.txt\n"
        "@@ -1,1 +1,2 @@\n"
        "-old\n"
        "\\ No newline at end of file\n"
        f"+{synthetic_aws}\n"
    )
    findings = SEC.scan_diff(diff_text)
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "SEC-003"
    assert findings[0]["line"] == 1
    assert findings[0]["path"] == "a.txt"


def test_deleted_file_dev_null_followed_by_new_file_sets_correct_path():
    synthetic_aws = "AKIA" + ("B" * 16)
    diff_text = (
        "diff --git a/mod.txt b/mod.txt\n"
        "--- a/mod.txt\n"
        "+++ b/mod.txt\n"
        "@@ -1 +1 @@\n"
        "-a\n"
        "+b\n"
        "diff --git a/old.txt b/old.txt\n"
        "deleted file mode 100644\n"
        "--- a/old.txt\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        "-gone\n"
        "diff --git a/new.txt b/new.txt\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/new.txt\n"
        "@@ -0,0 +1 @@\n"
        f"+{synthetic_aws}\n"
    )
    findings = SEC.scan_diff(diff_text)
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "SEC-003"
    assert findings[0]["line"] == 1
    assert findings[0]["path"] == "new.txt"


def test_quoted_git_path_and_unparseable_fallback():
    synthetic_aws = "AKIA" + ("B" * 16)
    diff_utf8 = (
        'diff --git "a/tests/kullan\\304\\261c\\304\\261.py" "b/tests/kullan\\304\\261c\\304\\261.py"\n'
        '--- "a/tests/kullan\\304\\261c\\304\\261.py"\n'
        '+++ "b/tests/kullan\\304\\261c\\304\\261.py"\n'
        "@@ -0,0 +1 @@\n"
        f"+{synthetic_aws}\n"
    )
    findings_utf8 = SEC.scan_diff(diff_utf8)
    assert len(findings_utf8) == 1
    assert findings_utf8[0]["path"] == "tests/kullanıcı.py"

    diff_quotes = (
        'diff --git "a/dir/a \\"b\\".txt" "b/dir/a \\"b\\".txt"\n'
        '--- "a/dir/a \\"b\\".txt"\n'
        '+++ "b/dir/a \\"b\\".txt"\n'
        "@@ -0,0 +1 @@\n"
        f"+{synthetic_aws}\n"
    )
    findings_quotes = SEC.scan_diff(diff_quotes)
    assert len(findings_quotes) == 1
    assert findings_quotes[0]["path"] == 'dir/a "b".txt'

    diff_unclosed = (
        'diff --git a/x.txt b/x.txt\n'
        '--- a/x.txt\n'
        '+++ "b/unclosed\n'
        "@@ -0,0 +1 @@\n"
        f"+{synthetic_aws}\n"
    )
    findings_unclosed = SEC.scan_diff(diff_unclosed)
    assert len(findings_unclosed) == 1
    assert findings_unclosed[0]["path"] == "<staged>"

    diff_bad_escape = (
        'diff --git a/x.txt b/x.txt\n'
        '--- a/x.txt\n'
        '+++ "b/\\999"\n'
        "@@ -0,0 +1 @@\n"
        f"+{synthetic_aws}\n"
    )
    findings_bad_escape = SEC.scan_diff(diff_bad_escape)
    assert len(findings_bad_escape) == 1
    assert findings_bad_escape[0]["path"] == "<staged>"


def test_clean_empty_and_none_diffs_return_empty():
    clean_diff = (
        "diff --git a/clean.py b/clean.py\n"
        "--- a/clean.py\n"
        "+++ b/clean.py\n"
        "@@ -1,2 +1,3 @@\n"
        " x = 1\n"
        "-y = 2\n"
        "+y = 3\n"
        "+z = 4\n"
    )
    assert SEC.scan_diff(clean_diff) == []
    assert SEC.scan_diff("") == []
    assert SEC.scan_diff(None) == []
