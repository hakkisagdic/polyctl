"""Pre-commit and repository secret, PII and dangerous policy scanner (P0-3).

Scans git staged diffs (`git diff --cached --no-ext-diff --no-textconv`) using `lib.git_binary()` or
specified repository paths for leaked credentials, API keys, private keys, PII (such as Turkish
National ID / TCKN in assignment context) and high-risk policy patterns before an agent commits.
Secrets and PII are always masked (`REDACTED`) in terminal and JSON output without trailing characters,
and low-entropy PII fingerprints never hash raw identity digits without an HMAC salt.
"""
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys

from . import lib as A

UTF8 = "utf-8"
_BINARY_SNIFF_BYTES = 8192
_CHUNK_BYTES = 1024 * 1024
_MAX_LINE_BYTES = 1024 * 1024

RULES = (
    {"id": "SEC-001", "severity": "BLOCKER", "title": "Anthropic API Key",
     "pattern": re.compile(r"\bsk-ant-(?:api03-)?[A-Za-z0-9_-]{20,}\b"),
     "remediation": "Remove the key, rotate it in Anthropic Console, and read ANTHROPIC_API_KEY from the environment."},
    {"id": "SEC-002", "severity": "BLOCKER", "title": "OpenAI API Key",
     "pattern": re.compile(r"\bsk-(?!ant-)(?:proj-|svcacct-)?[A-Za-z0-9_-]{24,}\b"),
     "remediation": "Remove the key, revoke it in OpenAI Dashboard, and read OPENAI_API_KEY from the environment."},
    {"id": "SEC-003", "severity": "BLOCKER", "title": "AWS Access Key ID",
     "pattern": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
     "remediation": "Remove the AWS key, deactivate it in IAM, and use short-lived IAM roles or environment variables."},
    {"id": "SEC-004", "severity": "BLOCKER", "title": "GitHub Personal Access Token",
     "pattern": re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{30,}\b"),
     "remediation": "Revoke the GitHub token immediately and inject GITHUB_TOKEN via environment or gh auth."},
    {"id": "SEC-005", "severity": "BLOCKER", "title": "PEM Private Key Block",
     "pattern": re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PRIVATE )?PRIVATE KEY-----"),
     "remediation": "Never commit private key material; store keys outside the repository and add *.pem/*.key to .gitignore."},
    {"id": "SEC-006", "severity": "HIGH", "title": "Slack / Payment Live Secret Token",
     "pattern": re.compile(r"\b(?:xox[baprs]-[0-9A-Za-z-]{20,}|sk_live_[0-9A-Za-z]{20,}|iyz_live_[0-9A-Za-z_]{16,})\b"),
     "remediation": "Rotate the Slack/payment secret and load it from environment variables."},
    {"id": "SEC-007", "severity": "HIGH", "title": "Credentials Embedded in URL",
     "pattern": re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^/\s:@]+:[^/\s@]{4,}@[^/\s]+\b"),
     "remediation": "Strip inline username:password from the URL and pass credentials via environment or header."},
    {"id": "SEC-008", "severity": "HIGH", "title": "Hardcoded PII / National Identity Number (TCKN)",
     "pattern": re.compile(r"(?i)(?:^|[^A-Za-z0-9])(?:tckn|tc_kimlik|kimlik_no|identity_?number)\b\s*[:=]\s*['\"]?([1-9][0-9]{10})['\"]?"),
     "remediation": "Remove hardcoded national identity numbers (KVKK PII) from source files and use synthetic fixtures."},
    {"id": "SEC-009", "severity": "HIGH", "title": "Google API Key",
     "pattern": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
     "remediation": "Remove the Google API key, rotate or restrict it in Google Cloud Console, and read it from the environment."},
    {"id": "SEC-010", "severity": "BLOCKER", "title": "npm Access Token",
     "pattern": re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"),
     "remediation": "Remove the npm token, revoke it in npm account settings, and load NPM_TOKEN from the environment."},
    {"id": "SEC-011", "severity": "BLOCKER", "title": "Hugging Face Access Token",
     "pattern": re.compile(r"\bhf_[A-Za-z0-9]{34}\b"),
     "remediation": "Remove the Hugging Face token, revoke it in Hugging Face settings, and read HF_TOKEN from the environment."},
)


def mask_secret(raw_value, *, rule_id=None):
    """Mask a sensitive match without exposing trailing characters or PII digits."""
    val = str(raw_value or "").strip()
    if not val or len(val) <= 4 or rule_id == "SEC-008":
        return "***REDACTED***"
    return f"{val[:2]}***REDACTED***" if len(val) < 16 else f"{val[:4]}***REDACTED***"


def fingerprint_secret(path, line_number, rule_id, raw_value):
    """Return a 16-hex finding fingerprint; never unsalted-hash low-entropy PII (SEC-008)."""
    salt = (os.environ.get("POLYCTL_SECURITY_SALT") or "").strip()
    if salt:
        msg = f"{path}:{line_number}:{rule_id}:{raw_value}".encode(UTF8, "surrogatepass")
        return "hmac-sha256:" + hmac.new(salt.encode(UTF8), msg, hashlib.sha256).hexdigest()[:16]
    payload = f"{path}:{line_number}:{rule_id}" if rule_id == "SEC-008" else f"{path}:{line_number}:{rule_id}:{raw_value}"
    return "sha256:" + hashlib.sha256(payload.encode(UTF8, "surrogatepass")).hexdigest()[:16]


def _make_finding(rule, path, line_no, raw):
    return {
        "rule_id": rule["id"], "severity": rule["severity"], "title": rule["title"],
        "path": path, "line": line_no, "masked_match": mask_secret(raw, rule_id=rule["id"]),
        "fingerprint": fingerprint_secret(path, line_no, rule["id"], raw),
        "remediation": rule["remediation"],
    }


def scan_text(text, path="<memory>"):
    """Scan `text` line by line and return masked finding dicts."""
    findings = []
    for line_no, line in enumerate((text or "").splitlines(), 1):
        for rule in RULES:
            for match in rule["pattern"].finditer(line):
                raw = match.group(1) if match.lastindex else match.group(0)
                findings.append(_make_finding(rule, path, line_no, raw))
    return findings


_DIFF_C_ESCAPES = {
    "a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, "\\": 92, '"': 34,
}


def _parse_diff_plus_path(raw_line, current_path):
    """Parse a diff header `+++ ...` path, decoding git C-style quoting or keeping `current_path` on `/dev/null`."""
    target = raw_line[4:].strip()
    if target == "/dev/null":
        return current_path
    if target.startswith("b/"):
        return target[2:] or "<staged>"
    if not target.startswith('"'):
        return current_path
    if len(target) < 2 or not target.endswith('"'):
        return "<staged>"
    inner, buf, i = target[1:-1], bytearray(), 0
    while i < len(inner):
        ch = inner[i]
        if ch == '"':
            return "<staged>"
        if ch == "\\":
            if i + 1 >= len(inner):
                return "<staged>"
            nxt = inner[i + 1]
            if i + 3 < len(inner) and all(c in "01234567" for c in inner[i + 1:i + 4]):
                val = int(inner[i + 1:i + 4], 8)
                if val > 255:
                    return "<staged>"
                buf.append(val)
                i += 4
                continue
            if nxt in _DIFF_C_ESCAPES:
                buf.append(_DIFF_C_ESCAPES[nxt])
                i += 2
                continue
            return "<staged>"
        buf.extend(ch.encode(UTF8))
        i += 1
    try:
        decoded = buf.decode(UTF8)
    except UnicodeDecodeError:
        return "<staged>"
    if decoded.startswith("b/") and decoded[2:]:
        return decoded[2:]
    return "<staged>"


def scan_diff(diff_text):
    """Scan only added lines (`+...`, excluding header `+++ ...`) in a unified git diff."""
    findings, current_path, current_line, in_header = [], "<staged>", 0, True
    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
    for raw_line in (diff_text or "").splitlines():
        if raw_line.startswith("diff --git "):
            in_header = True
            current_line = 0
            continue
        if m := hunk_re.match(raw_line):
            in_header = False
            current_line = int(m.group(1)) - 1
            continue
        if in_header:
            if raw_line.startswith("+++ "):
                current_path = _parse_diff_plus_path(raw_line, current_path)
            continue
        if raw_line.startswith("\\"):
            continue
        if raw_line.startswith("+"):
            current_line += 1
            added = raw_line[1:]
            for rule in RULES:
                for match in rule["pattern"].finditer(added):
                    raw = match.group(1) if match.lastindex else match.group(0)
                    findings.append(_make_finding(rule, current_path, max(1, current_line), raw))
        elif raw_line.startswith("-"):
            continue
        elif raw_line == "" or raw_line.startswith(" "):
            current_line += 1
    return findings


def _error_report(target, error_msg, scanned_files=None):
    out = {
        "ok": False, "verdict": "ERROR", "target": target, "error": error_msg,
        "total_findings": 0, "counts": {"BLOCKER": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0}, "findings": [],
    }
    if scanned_files is not None:
        out["scanned_files"] = scanned_files
    return out


def scan_staged(root):
    """Run `git diff --cached --no-ext-diff --no-textconv --unified=0` via `A.git_binary()`; fail closed if git fails."""
    try:
        proc = subprocess.run(
            [A.git_binary(), "-C", str(root), "diff", "--cached", "--no-ext-diff", "--no-textconv", "--unified=0", "--no-color"],
            capture_output=True, text=True, encoding=UTF8, errors="replace", check=False,
        )
    except OSError as exc:
        return _error_report("staged", f"git execution failed: {exc}")
    if proc.returncode != 0:
        return _error_report("staged", (proc.stderr or "").strip() or f"git diff --cached exited {proc.returncode}")
    return summarize_findings(scan_diff(proc.stdout or ""), target="staged")


def _within_root(root_real, candidate_real):
    try:
        return os.path.commonpath([root_real, candidate_real]) == root_real
    except ValueError:
        return False


def _scan_line_bytes(line_bytes, path, line_no, findings):
    """Decode one line (stripping a trailing CR) and append any rule findings."""
    if line_bytes.endswith(b"\r"):
        line_bytes = line_bytes[:-1]
    line = line_bytes.decode(UTF8, "replace")
    for rule in RULES:
        for match in rule["pattern"].finditer(line):
            raw = match.group(1) if match.lastindex else match.group(0)
            findings.append(_make_finding(rule, path, line_no, raw))


def _scan_file(path_real, root_real):
    """Stream-scan a file in 1 MiB chunks; return `(findings, skipped, truncated)`."""
    rel_path = os.path.relpath(path_real, root_real)
    findings, buf, line_no, truncated, discarding = [], b"", 0, False, False
    with open(path_real, "rb") as fh:
        chunk = fh.read(_CHUNK_BYTES)
        if b"\x00" in chunk[:_BINARY_SNIFF_BYTES]:
            return [], True, False
        while chunk:
            pos = 0
            if discarding:
                nl = chunk.find(b"\n")
                if nl == -1:
                    chunk = fh.read(_CHUNK_BYTES)
                    continue
                discarding = False
                pos = nl + 1
            while pos < len(chunk):
                nl = chunk.find(b"\n", pos)
                if nl == -1:
                    rem = chunk[pos:]
                    if len(buf) + len(rem) > _MAX_LINE_BYTES:
                        line_no += 1
                        _scan_line_bytes(buf + rem[:_MAX_LINE_BYTES - len(buf)], rel_path, line_no, findings)
                        buf, truncated, discarding = b"", True, True
                    else:
                        buf += rem
                    break
                seg = chunk[pos:nl]
                line_no += 1
                if len(buf) + len(seg) > _MAX_LINE_BYTES:
                    _scan_line_bytes(buf + seg[:_MAX_LINE_BYTES - len(buf)], rel_path, line_no, findings)
                    truncated = True
                else:
                    _scan_line_bytes(buf + seg, rel_path, line_no, findings)
                buf = b""
                pos = nl + 1
            chunk = fh.read(_CHUNK_BYTES)
    if buf:
        line_no += 1
        _scan_line_bytes(buf, rel_path, line_no, findings)
    return findings, False, truncated


def scan_paths(root, paths):
    """Scan specified files or directories under `root`; fail closed on paths outside `root` or missing paths."""
    findings, scanned_files, skipped_files, truncated_files, root_real = [], 0, 0, 0, os.path.realpath(root)

    def _record(f_findings, skipped, truncated):
        nonlocal scanned_files, skipped_files, truncated_files
        if skipped:
            skipped_files += 1
            return
        scanned_files += 1
        if truncated:
            truncated_files += 1
        findings.extend(f_findings)

    for item in paths or []:
        candidate = item if os.path.isabs(item) else os.path.join(root, item)
        candidate_real = os.path.realpath(candidate)
        if not _within_root(root_real, candidate_real):
            return _error_report("paths", f"refused path outside repository root: {item}", scanned_files)
        if not os.path.exists(candidate_real):
            return _error_report("paths", f"path does not exist: {item}", scanned_files)
        if os.path.isdir(candidate_real):
            for dirpath, dirnames, filenames in os.walk(candidate_real):
                dirnames[:] = [d for d in dirnames if d not in (".git", ".venv", "__pycache__", "node_modules")]
                for fname in sorted(filenames):
                    f_real = os.path.realpath(os.path.join(dirpath, fname))
                    if not _within_root(root_real, f_real):
                        continue
                    try:
                        _record(*_scan_file(f_real, root_real))
                    except OSError:
                        continue
        elif os.path.isfile(candidate_real):
            try:
                _record(*_scan_file(candidate_real, root_real))
            except OSError as exc:
                return _error_report("paths", f"cannot read {item}: {exc}", scanned_files)
    return summarize_findings(
        findings, target="paths", scanned_files=scanned_files,
        skipped_files=skipped_files, truncated_files=truncated_files,
    )


def summarize_findings(findings, target="staged", scanned_files=None, skipped_files=None, truncated_files=None):
    counts = {"BLOCKER": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0}
    for f in findings:
        sev = f.get("severity", "HIGH")
        counts[sev] = counts.get(sev, 0) + 1
    passed = (counts["BLOCKER"] == 0 and counts["HIGH"] == 0)
    out = {"ok": passed, "verdict": "PASS" if passed else "BLOCKED", "target": target,
           "total_findings": len(findings), "counts": counts, "findings": findings}
    if scanned_files is not None:
        out["scanned_files"] = scanned_files
    if skipped_files is not None:
        out["skipped_files"] = skipped_files
    if truncated_files is not None:
        out["truncated_files"] = truncated_files
    return out


def _write_reports(report, args):
    """Write the report files asked for and return `name=reason` for each that could not be; a scan that failed
    writes none, since a file with no findings in it reads as a clean one, and deletes the one an earlier scan left
    there, which would read as this scan's (FAB-1159)."""
    asked = {name: getattr(args, name, None) for name in ("sarif", "junit")}
    if not any(path is not None for path in asked.values()):
        return []
    from . import sarif         # here, since sarif reads this module's rules
    failed = []
    for name, write in (("sarif", sarif.write_sarif), ("junit", sarif.write_junit)):
        if asked[name] is None:
            continue
        try:
            if report["verdict"] != "ERROR":
                write(report, asked[name])
                continue
        except OSError as exc:
            failed.append(f"{name}={' '.join(str(exc).split())}")
        try:
            sarif.drop_old(asked[name])
        except OSError as exc:
            if report["verdict"] == "ERROR":
                failed.append(f"{name}=an earlier report may still be there: {' '.join(str(exc).split())}")
    return failed


def cmd_security_scan(cfg, args):
    """Run the deterministic pre-commit secret, PII and policy scanner (`polyctl security-scan`)."""
    root = cfg["root"]
    paths = getattr(args, "paths", None)
    report = scan_paths(root, paths) if paths else scan_staged(root)
    unwritten = _write_reports(report, args)
    as_json = getattr(args, "json", False)
    for reason in unwritten:
        print(f"SECURITY SCAN ERROR  {reason}", file=sys.stderr if as_json else sys.stdout)
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] and not unwritten else 1
    if report["verdict"] == "ERROR":
        print(f"SECURITY SCAN ERROR  target={report['target']}  {report.get('error', 'scan failed')}")
        return 1
    if report["ok"]:
        if unwritten:
            return 1
        extra = ""
        if report.get("skipped_files"):
            extra += f"  skipped={report['skipped_files']}"
        if report.get("truncated_files"):
            extra += f"  truncated={report['truncated_files']}"
        print(f"SECURITY SCAN PASS  target={report['target']}  findings=0{extra}")
        return 0
    print(f"SECURITY SCAN BLOCKED  target={report['target']}  BLOCKER={report['counts']['BLOCKER']}  HIGH={report['counts']['HIGH']}")
    for f in report["findings"]:
        print(f"  [{f['severity']}] {f['rule_id']} {f['path']}:{f['line']} — {f['title']} ({f['masked_match']}, {f['fingerprint']})")
        print(f"    remediation: {f['remediation']}")
    return 1
