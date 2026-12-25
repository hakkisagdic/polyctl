"""The report files `polyctl security-scan` writes for a CI: SARIF 2.1.0 (FAB-1159).

A report file is uploaded, often to where everyone who reads the repository reads it, so it holds what the terminal
shows and less: the masked match and the fingerprint, never the matched text, and a file's path with
whatever in it reads as a secret taken out, since a file can be named after the key it holds.
"""
import json
import os
import re
import stat
import urllib.parse

from . import __version__
from .security import RULES
from .storage import replace_file_durably

UTF8 = "utf-8"
SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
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
                "partialFingerprints": {"polyctl/v1": f["fingerprint"]},
            } for f in report["findings"]],
        }],
    }


def _write(path, data):
    """Write a report whole or not at all, over nothing but a file: a link in a pull request's checkout leads
    anywhere, and a device replaced is a device lost."""
    try:
        standing = os.lstat(path).st_mode
    except FileNotFoundError:
        standing = None
    if standing is not None and not stat.S_ISREG(standing):
        raise OSError(f"{path} is there and is not a regular file")
    replace_file_durably(path, data)


def write_sarif(report, path):
    """Write the report's SARIF log to `path`; OSError when it cannot be written."""
    _write(path, (json.dumps(to_sarif(report), indent=2) + "\n").encode(UTF8))
