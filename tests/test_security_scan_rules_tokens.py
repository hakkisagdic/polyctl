# gate: kritik
"""Tests for SEC-009 (Google API Key), SEC-010 (npm), and SEC-011 (Hugging Face) rules (FAB-1002)."""
from polyctl import security as SEC


def test_google_api_key_detected_and_blocks():
    val = "AIza" + ("A" * 35)
    findings = SEC.scan_text(f'key = "{val}"')
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "SEC-009"
    assert findings[0]["severity"] == "HIGH"
    assert val not in findings[0]["masked_match"]
    assert SEC.summarize_findings(findings)["ok"] is False


def test_npm_access_token_detected_and_blocks():
    val = "npm_" + ("a" * 36)
    findings = SEC.scan_text(f'token = "{val}"')
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "SEC-010"
    assert findings[0]["severity"] == "BLOCKER"
    assert val not in findings[0]["masked_match"]
    assert SEC.summarize_findings(findings)["ok"] is False


def test_huggingface_token_detected_and_blocks():
    val = "hf_" + ("a" * 34)
    findings = SEC.scan_text(f'token = "{val}"')
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "SEC-011"
    assert findings[0]["severity"] == "BLOCKER"
    assert val not in findings[0]["masked_match"]
    assert SEC.summarize_findings(findings)["ok"] is False


def test_short_tokens_do_not_match():
    short_google = "AIza" + ("A" * 34)
    short_npm = "npm_" + ("a" * 35)
    short_hf = "hf_" + ("a" * 33)
    assert SEC.scan_text(f'g = "{short_google}"') == []
    assert SEC.scan_text(f'n = "{short_npm}"') == []
    assert SEC.scan_text(f'h = "{short_hf}"') == []


def test_word_boundary_prevents_false_positives():
    assert SEC.scan_text("shelf_" + ("a" * 34)) == []
    assert SEC.scan_text("SaaIza" + ("A" * 35)) == []
    assert SEC.scan_text("mynpm_" + ("a" * 36)) == []


def test_existing_rules_order_unchanged():
    assert [r["id"] for r in SEC.RULES[:8]] == [f"SEC-00{i}" for i in range(1, 9)]
    assert [r["id"] for r in SEC.RULES[8:]] == ["SEC-009", "SEC-010", "SEC-011"]
