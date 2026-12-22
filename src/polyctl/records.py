"""Arsenal common record format v1 (`arsenal-kayit/1`), schema validator, tailer and opt-in writer.

Standard library only. Never logs secrets, message bodies or personal paths.
When the records root directory does not exist, polyctl writes nothing and leaves
all existing behaviour untouched.
"""
from datetime import datetime, timezone
import functools
import json
import math
import os
import re
import sys
import time

from . import lib as A

UTF8 = "utf-8"
SCHEMA_VERSION = "arsenal-kayit/1"
SCHEMA_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "schemas",
    "arsenal-kayit-1.schema.json",
)

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_FINDINGS = 3
DETAIL_MAX_LEN = 500

_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?Z$")
_SAFE_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_TOOL_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_DEFAULT_HOME = A.HOME


@functools.lru_cache(maxsize=1)
def load_schema():
    """Load and cache the packaged `arsenal-kayit-1.schema.json` specification."""
    with open(SCHEMA_PATH, encoding=UTF8) as fh:
        return json.load(fh)


def _effective_home(environ):
    """Resolve the active home directory, respecting test monkeypatches on HOME or lib.HOME."""
    env_home = (environ.get("HOME") or "").strip()
    if env_home and env_home != _DEFAULT_HOME:
        return os.path.expanduser(env_home)
    if A.HOME != _DEFAULT_HOME:
        return A.HOME
    return os.path.expanduser("~")


def records_root(env=None):
    """Return `${ARSENAL_RECORDS_DIR:-${XDG_STATE_HOME:-~/.local/state}/arsenal/records}`."""
    environ = os.environ if env is None else env
    direct = (environ.get("ARSENAL_RECORDS_DIR") or "").strip()
    if direct:
        return os.path.expanduser(direct)
    xdg = (environ.get("XDG_STATE_HOME") or "").strip()
    state_home = os.path.expanduser(xdg) if xdg else os.path.join(_effective_home(environ), ".local", "state")
    return os.path.join(state_home, "arsenal", "records")


def parse_utc_ts(value):
    """Parse an `arsenal-kayit/1` UTC ISO 8601 `Z` timestamp into an epoch float."""
    if not isinstance(value, str):
        raise ValueError("timestamp must be a string")
    match = _TS_RE.fullmatch(value)
    if not match:
        raise ValueError("timestamp must be UTC ISO 8601 ending in Z")
    base, frac = match.group(1), match.group(2)
    dt = datetime.strptime(base, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    epoch = dt.timestamp()
    if frac:
        epoch += int(frac.ljust(9, "0")) / 1_000_000_000.0
    return epoch


def utc_now_iso(now=None):
    """Format `now` (or current UTC time) as `YYYY-MM-DDTHH:MM:SSZ`."""
    ts = time.time() if now is None else float(now)
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _matches_json_type(value, expected_type):
    """Check a Python value against a single JSON Schema primitive type name."""
    if expected_type == "null":
        return value is None
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "number":
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(float(value))
        )
    if expected_type == "array":
        return isinstance(value, list)
    if expected_type == "object":
        return isinstance(value, dict)
    return False


def _type_matches(value, type_spec):
    """Return True if `value` matches JSON Schema `type` (single string or list)."""
    if isinstance(type_spec, list):
        return any(_matches_json_type(value, item) for item in type_spec)
    return _matches_json_type(value, type_spec)


def _safe_field_name(name):
    """Return `name` if it is a benign short identifier, else `<extra>`, never leaking values."""
    if isinstance(name, str) and _SAFE_KEY_RE.fullmatch(name):
        return name
    return "<extra>"


def validate_record(row, schema=None):
    """Validate a decoded record dict against `arsenal-kayit-1.schema.json`.

    Returns a list of `(field, reason)` tuples. Never includes any field values.
    """
    if not isinstance(row, dict):
        return [("<row>", "not_object")]
    spec = load_schema() if schema is None else schema
    props = spec.get("properties") or {}
    findings = []

    for req in spec.get("required") or ():
        if req not in row:
            findings.append((req, "missing"))

    if spec.get("additionalProperties") is False:
        for key in row:
            if key not in props:
                findings.append((_safe_field_name(key), "unknown_field"))

    for field, prop in props.items():
        if field not in row:
            continue
        value = row[field]
        expected_type = prop.get("type")
        if expected_type is not None and not _type_matches(value, expected_type):
            findings.append((field, "invalid_type"))
            continue
        if value is None:
            continue
        if "const" in prop and value != prop["const"]:
            findings.append((field, "invalid_const"))
            continue
        if "enum" in prop and value not in prop["enum"]:
            findings.append((field, "invalid_enum"))
            continue
        if isinstance(value, str):
            min_len = prop.get("minLength")
            if min_len is not None and len(value) < min_len:
                findings.append((field, "too_short"))
                continue
            max_len = prop.get("maxLength")
            if max_len is not None and len(value) > max_len:
                findings.append((field, "too_long"))
                continue
            pattern = prop.get("pattern")
            if pattern is not None and re.fullmatch(pattern, value) is None:
                findings.append((field, "invalid_pattern"))
                continue
            if prop.get("format") == "date-time":
                try:
                    parse_utc_ts(value)
                except ValueError:
                    findings.append((field, "invalid_format"))
                    continue
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            minimum = prop.get("minimum")
            if minimum is not None and float(value) < float(minimum):
                findings.append((field, "below_minimum"))
                continue

    return findings


def validate_file(path, schema=None):
    """Validate every non-empty line in a JSONL file.

    Returns a list of `(path, line_no, field, reason)` tuples. Never includes raw line text or values.
    Raises OSError if `path` cannot be opened or read.
    """
    spec = load_schema() if schema is None else schema
    findings = []
    with open(path, "rb") as fh:
        for line_no, raw_line in enumerate(fh, 1):
            if not raw_line.strip():
                continue
            try:
                text = raw_line.decode(UTF8)
            except UnicodeDecodeError:
                findings.append((path, line_no, "<line>", "invalid_utf8"))
                continue
            try:
                row = json.loads(text)
            except ValueError:
                findings.append((path, line_no, "<json>", "invalid_json"))
                continue
            for field, reason in validate_record(row, schema=spec):
                findings.append((path, line_no, field, reason))
    return findings


def validate_path(target, schema=None):
    """Validate a file or directory tree of `*.jsonl` files.

    Returns `(findings, errors)` where `findings` is a list of `(file, line, field, reason)`
    and `errors` is a list of unreadable-path descriptions (without field values).
    """
    spec = load_schema() if schema is None else schema
    findings = []
    errors = []

    if not os.path.lexists(target):
        return findings, [f"{target}: path does not exist"]

    if os.path.isfile(target):
        try:
            findings.extend(validate_file(target, schema=spec))
        except OSError as exc:
            errors.append(f"{target}: cannot read ({type(exc).__name__})")
        return findings, errors

    if os.path.isdir(target):
        def _on_walk_error(exc):
            where = getattr(exc, "filename", None) or target
            errors.append(f"{where}: cannot read ({type(exc).__name__})")

        for dirpath, dirnames, filenames in os.walk(target, onerror=_on_walk_error):
            dirnames.sort()
            for fname in sorted(filenames):
                if not fname.endswith(".jsonl"):
                    continue
                fpath = os.path.join(dirpath, fname)
                if not os.path.isfile(fpath):
                    errors.append(f"{fpath}: not a regular file")
                    continue
                try:
                    findings.extend(validate_file(fpath, schema=spec))
                except OSError as exc:
                    errors.append(f"{fpath}: cannot read ({type(exc).__name__})")
        return findings, errors

    errors.append(f"{target}: cannot read")
    return findings, errors


def _sanitize_text(text, max_len=DETAIL_MAX_LEN):
    """Collapse whitespace, redact secret patterns and personal home prefixes, and cap length."""
    if text is None:
        return None
    cleaned = " ".join(str(text).split())
    if not cleaned:
        return None
    home = _effective_home(os.environ)
    if home and home != "/":
        cleaned = cleaned.replace(home, "~")
    cleaned = A.redact(cleaned)
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3] + "..."
    return cleaned


def _opt_str(value, max_len):
    """Collapse whitespace, replace home prefix, redact secret patterns, and cap length."""
    if value is None:
        return None
    text = " ".join(str(value).split())
    if not text:
        return None
    home = _effective_home(os.environ)
    if home and home != "/":
        home_prefix = home.rstrip("/")
        if home_prefix:
            text = text.replace(home_prefix, "~")
    text = A.redact(text)
    text = text[:max_len]
    return text or None


def make_record(
    tool,
    kind,
    ok=None,
    *,
    item=None,
    lane=None,
    run=None,
    slice=None,
    gate=None,
    source=None,
    quota=None,
    cost_usd=None,
    detail=None,
    undo=None,
    ts=None,
):
    """Build a canonical `arsenal-kayit/1` dict with all 15 fields present (unknowns as None)."""
    return {
        "v": SCHEMA_VERSION,
        "ts": ts if ts is not None else utc_now_iso(),
        "tool": tool,
        "kind": kind,
        "ok": ok,
        "item": _opt_str(item, 200),
        "lane": _opt_str(lane, 100),
        "run": _opt_str(run, 200),
        "slice": _opt_str(slice, 100),
        "gate": _opt_str(gate, 100),
        "source": _opt_str(source, 100),
        "quota": _opt_str(quota, 100),
        "cost_usd": cost_usd,
        "detail": _sanitize_text(detail, DETAIL_MAX_LEN),
        "undo": _sanitize_text(undo, DETAIL_MAX_LEN),
    }


def _append_line(path, line_bytes):
    """Append one complete line atomically using O_APPEND when supported."""
    if hasattr(os, "O_APPEND"):
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        fd = os.open(path, flags, 0o644)
        try:
            view = memoryview(line_bytes)
            written = 0
            while written < len(line_bytes):
                written += os.write(fd, view[written:])
        finally:
            os.close(fd)
    else:
        with open(path, "ab") as fh:
            fh.write(line_bytes)


def write_record(row, *, records_dir=None):
    """Write one validated record to `<root>/<tool>/<YYYY-MM-DD>.jsonl` if `<root>` exists.

    Opt-in contract: if the records root directory does not exist, returns None and creates
    nothing.
    """
    base = records_dir if records_dir is not None else records_root()
    if not base or not os.path.isdir(base):
        return None
    findings = validate_record(row)
    if findings:
        raise ValueError(f"invalid record: {findings[0][0]} ({findings[0][1]})")
    tool = row["tool"]
    if not _TOOL_RE.fullmatch(tool):
        raise ValueError("invalid tool name")
    day = row["ts"][:10]
    tool_dir = os.path.join(base, tool)
    os.makedirs(tool_dir, exist_ok=True)
    target = os.path.join(tool_dir, f"{day}.jsonl")
    payload = (json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode(UTF8)
    _append_line(target, payload)
    return target


def _safe_running_slice(root):
    """Return the running slice id in `root`, or None without raising."""
    if not root:
        return None
    try:
        current = A.running_slice(root)
        if isinstance(current, dict):
            return current.get("id")
    except Exception:
        return None
    return None


def _env_opt(name):
    value = (os.environ.get(name) or "").strip()
    return value or None


def emit_polyctl_record(cfg, kind, rc, args=None):
    """Opt-in record emission for polyctl `verify`, `review`, `commit-ok` and `commit`.

    Never creates the records root directory and never raises or alters command behaviour.
    """
    try:
        base = records_root()
        if not base or not os.path.isdir(base):
            return None
        code = 0 if rc is None else int(rc)
        root = cfg.get("root") if isinstance(cfg, dict) else None
        slice_id = _safe_running_slice(root)
        profile = getattr(args, "profile", None) if args is not None else None
        action = getattr(args, "action", None) if args is not None else None
        if kind == "verify":
            gate = profile or "verify"
            detail = f"verify profile={profile} exit={code}" if profile else f"verify exit={code}"
        elif kind == "review":
            gate = f"review:{action}" if action else "review"
            detail = f"review action={action} exit={code}" if action else f"review exit={code}"
        elif kind == "commit-ok":
            gate = profile or "commit-ok"
            detail = f"commit-ok profile={profile} exit={code}" if profile else f"commit-ok exit={code}"
        else:
            gate = kind
            detail = f"{kind} exit={code}"
        undo = "git reset --soft HEAD~1" if kind == "commit" and code == 0 else None
        row = make_record(
            tool="polyctl",
            kind=kind,
            ok=(code == 0),
            item=_env_opt("ARSENAL_ITEM"),
            lane=_env_opt("ARSENAL_LANE"),
            run=_env_opt("ARSENAL_RUN"),
            slice=slice_id,
            gate=gate,
            source=_env_opt("ARSENAL_SOURCE"),
            detail=detail,
            undo=undo,
        )
        return write_record(row, records_dir=base)
    except Exception:
        return None


def tail_records(*, tool=None, since=None, limit=20, records_dir=None):
    """Read and filter records from `records_dir` (newest `limit` in chronological order)."""
    base = records_dir if records_dir is not None else records_root()
    if not base or not os.path.lexists(base):
        return []
    if not os.path.isdir(base):
        raise OSError(f"{base}: not a directory")

    entries = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames.sort()
        for fname in sorted(filenames):
            if not fname.endswith(".jsonl"):
                continue
            fpath = os.path.join(dirpath, fname)
            if not os.path.isfile(fpath):
                continue
            rel = os.path.relpath(fpath, base)
            with open(fpath, "rb") as fh:
                for line_no, raw_line in enumerate(fh, 1):
                    if not raw_line.strip():
                        continue
                    try:
                        row = json.loads(raw_line.decode(UTF8))
                    except (UnicodeDecodeError, ValueError):
                        continue
                    if not isinstance(row, dict):
                        continue
                    if tool is not None and row.get("tool") != tool:
                        continue
                    try:
                        ts_epoch = parse_utc_ts(row.get("ts"))
                    except ValueError:
                        continue
                    if since is not None and ts_epoch < since:
                        continue
                    entries.append((ts_epoch, rel, line_no, row))

    entries.sort(key=lambda item: (item[0], item[1], item[2]))
    if limit is not None and limit > 0:
        entries = entries[-limit:]
    return [item[3] for item in entries]


def cmd_records_help(cfg, args):
    """Handle bare `polyctl records` with no subcommand."""
    print("usage: polyctl records {validate,tail} ...", file=sys.stderr)
    return EXIT_USAGE


def cmd_records_validate(cfg, args):
    """Validate an `arsenal-kayit/1` file or records directory."""
    findings, errors = validate_path(args.path)
    as_json = bool(getattr(args, "json", False))
    if errors:
        if as_json:
            print(json.dumps({"ok": False, "errors": errors, "findings": []}, ensure_ascii=False))
        else:
            for err in errors:
                print(err, file=sys.stderr)
        return EXIT_USAGE
    if findings:
        if as_json:
            payload = {
                "ok": False,
                "findings": [
                    {"file": path, "line": line_no, "field": field, "reason": reason}
                    for path, line_no, field, reason in findings
                ],
            }
            print(json.dumps(payload, ensure_ascii=False))
        else:
            for path, line_no, field, reason in findings:
                print(f"{path}:{line_no}: {field} ({reason})")
        return EXIT_FINDINGS
    if as_json:
        print(json.dumps({"ok": True, "findings": []}, ensure_ascii=False))
    return EXIT_OK


def _format_tail_row(row):
    """Format one record as a compact human-readable line."""
    ok_val = row.get("ok")
    status = "ok" if ok_val is True else "fail" if ok_val is False else "-"
    parts = [
        str(row.get("ts") or "?"),
        f"{str(row.get('tool') or '?'):<10}",
        f"{str(row.get('kind') or '?'):<10}",
        f"{status:<4}",
    ]
    if row.get("slice"):
        parts.append(f"slice={row['slice']}")
    elif row.get("item"):
        parts.append(f"item={row['item']}")
    if row.get("gate"):
        parts.append(f"gate={row['gate']}")
    if row.get("detail"):
        parts.append(str(row["detail"]))
    return "  ".join(parts)


def cmd_records_tail(cfg, args):
    """Print the newest matching records from the Arsenal records directory."""
    limit = getattr(args, "n", 20)
    if limit is None:
        limit = 20
    if limit < 0:
        print("polyctl records tail: -n must be 0 or greater", file=sys.stderr)
        return EXIT_USAGE

    since_arg = getattr(args, "since", None)
    since_epoch = None
    if since_arg is not None:
        if hasattr(since_arg, "moment"):
            since_epoch = since_arg.moment()
        elif isinstance(since_arg, (int, float)):
            since_epoch = float(since_arg)
        else:
            try:
                since_epoch = A.parse_time(str(since_arg)).moment()
            except ValueError as exc:
                print(f"polyctl records tail: {exc}", file=sys.stderr)
                return EXIT_USAGE

    try:
        rows = tail_records(
            tool=getattr(args, "tool", None),
            since=since_epoch,
            limit=limit,
        )
    except OSError as exc:
        print(f"polyctl records tail: {exc}", file=sys.stderr)
        return EXIT_USAGE

    as_json = bool(getattr(args, "json", False))
    if as_json:
        for row in rows:
            print(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
    else:
        for row in rows:
            print(_format_tail_row(row))
    return EXIT_OK
