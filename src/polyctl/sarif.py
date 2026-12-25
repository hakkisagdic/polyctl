"""The report files `polyctl security-scan` writes for a CI: SARIF 2.1.0 (FAB-1159) and JUnit XML (FAB-1160).

A report file is uploaded, often to where everyone who reads the repository reads it, so it holds what the terminal
shows and less: the masked match and the fingerprint, never the matched text, and a file's path with
whatever in it reads as a secret taken out, since a file can be named after the key it holds.
"""
import hashlib
import json
import os
import re
import stat
import urllib.parse
import xml.etree.ElementTree as ET

from . import __version__
from .security import RULES
from .storage import replace_file_durably

UTF8 = "utf-8"
SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
SUITE = "polyctl-security-scan"
# What XML 1.0 has no way to write, not even escaped; a file name may hold any of it.
_NOT_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_LEVELS = {"BLOCKER": "error", "HIGH": "error", "MEDIUM": "warning", "LOW": "note"}


def _anywhere(rule):
    """The rule's pattern without its word boundaries: `backup_AKIA...csv` has none before the key, and is still named
    after it. `sk-` keeps one, or every long `task-...` file name would read as an OpenAI key."""
    text = rule["pattern"].pattern.replace(r"\b", "").replace("(?i)", "")
    lead = "(?<![A-Za-z0-9])" if text.startswith("sk-") else ""
    return re.compile(f"{lead}(?:{text})", rule["pattern"].flags)


# In a path an identity number has no `tckn=` before it, and a URL's `//` is one `/`, so both are read bare there.
_PATH_SECRETS = tuple(_anywhere(rule) for rule in RULES) + (
    re.compile(r"(?<![0-9])[1-9][0-9]{10}(?![0-9])"), re.compile(r"[^/\s:@]+:[^/\s@]{4,}@"))


def _shown_path(path):
    """`path` with forward slashes, and REDACTED where it holds what a rule finds in a file."""
    path = str(path).replace(os.sep, "/")
    for pattern in _PATH_SECRETS:
        path = pattern.sub("REDACTED", path)
    return path


def _fingerprint(finding):
    """The finding's fingerprint; where its path is redacted, one made of the redacted path. An unsalted hash of a path
    that holds an identity number gives the number back to whoever tries them all."""
    shown = _shown_path(finding["path"])
    if finding["fingerprint"].startswith("hmac-") or shown == str(finding["path"]).replace(os.sep, "/"):
        return finding["fingerprint"]
    text = f"{shown}:{finding['line']}:{finding['rule_id']}"
    return "sha256:" + hashlib.sha256(text.encode(UTF8, "surrogatepass")).hexdigest()[:16]


def _uri(path):
    """The path as a relative URI reference, percent-encoded; a name that is not UTF-8 keeps its own bytes."""
    raw = _shown_path(path).encode(UTF8, "surrogatepass" if os.name == "nt" else "surrogateescape")
    return urllib.parse.quote(raw, safe="/")


def to_sarif(report):
    """The SARIF 2.1.0 log of a `security.summarize_findings` report."""
    return {
        "$schema": SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": [{
            "tool": {"driver": {"name": "polyctl", "version": __version__, "rules": [
                {"id": rule["id"], "shortDescription": {"text": rule["title"]}, "help": {"text": rule["remediation"]},
                 "defaultConfiguration": {"level": _LEVELS[rule["severity"]]}} for rule in RULES]}},
            "results": [{
                "ruleId": f["rule_id"],
                "level": _LEVELS.get(f["severity"], "error"),
                "message": {"text": f"{f['title']} ({f['masked_match']}). {f['remediation']}"},
                "locations": [{"physicalLocation": {"artifactLocation": {"uri": _uri(f["path"])},
                                                    "region": {"startLine": f["line"]}}}],
                "partialFingerprints": {"polyctl/v1": _fingerprint(f)},
            } for f in report["findings"]],
        }],
    }


def _xml(text):
    return _NOT_XML.sub("\ufffd", text)


def to_junit(report):
    """The JUnit XML of a `security.summarize_findings` report, as bytes: one suite, with a failed test case for each
    finding, or one that passed when there is none."""
    findings = report["findings"]
    suite = ET.Element("testsuite", name=SUITE, tests=str(len(findings) or 1), failures=str(len(findings)), errors="0",
                       skipped="0")
    for f in findings:
        case = ET.SubElement(suite, "testcase", classname=f"{SUITE}.{f['rule_id']}",
                             name=_xml(f"{_shown_path(f['path'])}:{f['line']}"))
        failure = ET.SubElement(case, "failure", type=f["rule_id"], message=_xml(f"{f['title']} ({f['masked_match']})"))
        failure.text = _xml(f"{f['severity']}: {f['remediation']}\n{_fingerprint(f)}")
    if not findings:
        ET.SubElement(suite, "testcase", classname=SUITE, name="no findings")
    return ET.tostring(suite, encoding=UTF8, xml_declaration=True)


def _stands(path):
    """Whether a file is at `path`; OSError where a report has no business: a link in a pull request's checkout leads
    anywhere, and a device replaced is a device lost. A folder on the way that is a link is no better, inside the
    directory the scan runs in; outside it the path is the caller's own. Each folder is asked about as it is written:
    `reports/..` is not this directory where `reports` is a link, and was taken for it (FAB-1159)."""
    here = os.getcwd()
    words = os.path.join(here, path).replace(os.altsep or os.sep, os.sep).split(os.sep)
    for end in range(1, len(words)):
        folder = os.sep.join(words[:end])
        if os.path.abspath(folder or os.sep).startswith(os.path.join(here, "")) and os.path.islink(folder):
            raise OSError(f"{folder} is a link")
    try:
        standing = os.lstat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return False
    if not stat.S_ISREG(standing):
        raise OSError(f"{path} is there and is not a regular file")
    return True


def _write(path, data):
    """Write a report whole or not at all, over nothing but a file."""
    _stands(path)
    replace_file_durably(path, data)


def drop_old(path):
    """Delete the report an earlier scan left at `path`: beside a scan that wrote none it reads as that scan's own."""
    if _stands(path):
        os.remove(path)


def write_sarif(report, path):
    """Write the report's SARIF log to `path`; OSError when it cannot be written."""
    _write(path, (json.dumps(to_sarif(report), indent=2) + "\n").encode(UTF8))


def write_junit(report, path):
    """Write the report's JUnit XML to `path`; OSError when it cannot be written."""
    _write(path, to_junit(report) + b"\n")
