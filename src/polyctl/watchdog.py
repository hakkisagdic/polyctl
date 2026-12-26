#!/usr/bin/env python3
"""polyctl-watchdog — restart a stalled implementer, cheaply.

Turn-based agents stop when a turn ends, mid-slice or not. Something has to
notice and nudge. Detection here is free: a file mtime and a few `git` calls.
Only the nudge itself costs anything, and it costs exactly what the work would
have cost when a human noticed twenty minutes later.

Guards, in order — the point is to spend nothing when spending would not help:

  -1. Has a human taken the tree?           (.polyctl/hold — overrides everything)
  -1b. Has the running slice spent past its budget, or is a reading its budget needs missing?
                                             (park it; nothing resumes it)
  0. Is an agent already WORKING here?      (cwd match AND a moving transcript; a
                                             process alive but long silent is hung,
                                             and is reaped rather than waited on)
  1. Is the session actually idle?          (mtime)
  1b. Did it stop on its usage limit?       (park the running slice until the reset)
  2. Is there open work to continue?        (mailbox / dirty tree / NEEDS_CHANGES)
  2b. Did the queue run dry rather than end? (wake the architect, not the implementer)
  3. Is the slice over its round budget?    (if so: notify a human, never nudge)
  4. Is there provider quota left?          (keyflip, if installed)
  4b. Is the provider itself degraded?      (5xx at the end of our own nudge log)
  4c. Are reports sitting unhandled?        (wake the architect — its own pid guard)
  5. Did the last nudge achieve anything?   (backoff, then hand over to a human)
  6. Has a person seen what a harness reads here? (asked before every turn it
                                             starts: configuration an agent changed
                                             and nobody saw holds them all)

Run it from cron/launchd every couple of minutes, or once by hand.

    polyctl-watchdog --root ~/work/project            # act
    polyctl-watchdog --root ~/work/project --dry-run  # decide, change nothing
"""
import argparse
import contextlib
from contextvars import ContextVar
import hashlib
import io
import json
import math
import os
import re
import subprocess
import shutil  # noqa: F401  (tests monkeypatch W.shutil.which)
import signal
import sys
import time

from . import journal as J
from . import language
from . import lib as A
from . import settings as S
from .procs import TableUnreadable

STATE_DIR = os.path.join(A.HOME, ".polyctl")
_DRY_RUN = ContextVar("polyctl_watchdog_dry_run", default=False)
# A cycle after a long silence gathers what it would ring into one notice (RESUME-QUIET).
_RESUME = ContextVar("polyctl_watchdog_resume", default=None)

# Every decision line this module prints is also kept, so a cycle can be read
# back as a trace: what was measured, what was decided, in what order. The one
# question that cost this project the most — "why did it not act?" — used to be
# answerable only by reading a log of prose. `polyctl watchdog explain` runs a dry
# cycle and prints the trace; `polyctl watchdog trace` reads the recorded ones.
import builtins as _builtins
UTF8 = "utf-8"    # every text file polyctl writes or reads; Windows would otherwise use cp1252
_TRACE = []
_FACTS = {}


def print(*args, **kw):
    line = " ".join(str(a) for a in args)
    _TRACE.append(line)
    _builtins.print(*args, **kw)


def cycles_path(root):
    key = A.project_key(root)
    return os.path.join(STATE_DIR, A.project_file_name("cycles", key))


def record_cycle(root, args, started=None):
    if getattr(args, "dry_run", False):
        return
    now = time.time()
    rec = {"at": int(now), "verdict": _TRACE[-1] if _TRACE else "",
           "trace": list(_TRACE), "facts": dict(_FACTS)}
    if started is not None:
        # Without a start, a cycle that ran for minutes and a machine that ran
        # none leave the same gap in this log.
        rec.update(started=int(started), seconds=round(now - started, 1))
    try:
        p = cycles_path(root)
        os.makedirs(STATE_DIR, exist_ok=True)
        if os.path.exists(p) and os.path.getsize(p) > 2_000_000:
            tail = open(p, errors="replace", encoding=UTF8).read()[-1_000_000:]
            open(p, "w", encoding=UTF8).write(tail[tail.find("\n") + 1:])
        with open(p, "a", encoding=UTF8) as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def cycles(root, last=20):
    p = cycles_path(root)
    if not os.path.exists(p):
        return []
    rows = []
    for line in open(p, errors="replace", encoding=UTF8):
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass
    return rows[-last:]


# What a nudge, a wake and a refill tell the turn they start is in language.py, in the project's language,
# read with the config each cycle loads (LANGUAGE-PROMPTS): `prompt.nudge` with what a nudge adds,
# `prompt.wake` and `prompt.refill`.


def cycle_health(root, last=720):
    """How long recent cycles took, and the longest silence between two of them.

    A gap in the cycle log has two causes - no cycle ran, or one ran for minutes
    and held the next back - and a row that carries only its end time cannot tell
    them apart. One project's log once showed gaps of 5 to 27 minutes over four
    and a half hours with no sleep recorded, and nothing on disk could say which
    it was. Rows written before `started` existed count by their end times.
    """
    rows = [r for r in cycles(root, last) if isinstance(r.get("at"), (int, float))]
    if not rows:
        return None
    timed = [r for r in rows if isinstance(r.get("seconds"), (int, float))]
    longest = max(timed, key=lambda r: r["seconds"]) if timed else None
    gap, gap_at = 0, None
    for previous, current in zip(rows, rows[1:]):
        silence = current.get("started", current["at"]) - previous["at"]
        if silence > gap:
            gap, gap_at = silence, current["at"]

    def when(t):
        return time.strftime("%d %b %H:%M", time.localtime(t))

    return {"count": len(rows),
            "longest_seconds": longest["seconds"] if longest else None,
            "longest_at": when(longest["at"]) if longest else None,
            "gap_minutes": gap / 60, "gap_at": when(gap_at) if gap_at else None}


def child_path():
    """A PATH the nudged agent can actually build with.

    Two different failures hide here. launchd gives us a minimal PATH, so we
    cannot find the agent CLI. And the agent we spawn inherits whatever PATH we
    hand it — if that lacks the toolchain (node, npm, a version-manager shim),
    the agent starts its turn and then cannot run its own gates. Resolve both by
    building one PATH that covers the user's real toolchain, including any
    version-manager shim directory the current interpreter can see.
    """
    parts = [os.environ.get("PATH", "")]
    # A bundle's CLI may be off PATH: hand children the same declared install directories
    # binary_candidates searches, including those outside the home (WARP-ADAPTER).
    for d in list(S.get(None, "binaries.extra_dirs")) + list(A._BIN_DIRS) + [
            "/usr/bin", "/bin", "/usr/sbin", "/sbin"]:
        parts.append(os.path.expanduser(d))
    # Version-manager installs keep node beside the agent binary; a wake that
    # resolves the newest agent there must find that node too.
    agents = sorted({binary for adapter in A.package_adapters().values()
                     if (adapter.get("detect") or {}).get("processes") for binary in A.adapter_binaries(adapter)})
    for cand in [c for binary in agents for c in A.binary_candidates(binary)] + A.binary_candidates("node"):
        parts.append(os.path.dirname(cand))
    # fnm / nvm / asdf style shims: whichever one currently owns `node`
    node = A.program_path("node")
    if node:
        parts.append(os.path.dirname(node))
    for base in ("~/.local/state/fnm_multishells", "~/.nvm/versions/node", "~/.asdf/shims"):
        b = os.path.expanduser(base)
        if os.path.isdir(b):
            try:
                for entry in sorted(os.listdir(b), reverse=True)[:3]:
                    cand = os.path.join(b, entry, "bin")
                    if os.path.isdir(cand):
                        parts.append(cand)
                    elif os.path.isdir(os.path.join(b, entry)):
                        parts.append(os.path.join(b, entry))
            except OSError:
                pass
    seen, out = set(), []
    for chunk in os.pathsep.join(parts).split(os.pathsep):
        if chunk and chunk not in seen:
            seen.add(chunk)
            out.append(chunk)
    return os.pathsep.join(out)


# Legacy call sites that do not declare an audience are classified by title.
# Explicit audience is authoritative: wording and localization must never turn a
# human alarm into an architect-only ledger row (or vice versa).
HUMAN_AUDIENCE = ("out of quota", "agent stuck", "nudge failed", "watchdog",
                  "turns piling up", "needs you", "provider degraded")


def for_human(title):
    # Match the words after the "<project>: " prefix only. Titles name the project,
    # and a project called, say, "watchdog-lab" must not turn every alert it raises
    # into a human one by its name alone.
    subject = title.split(": ", 1)[1] if ": " in title else title
    return any(k in subject.lower() for k in HUMAN_AUDIENCE)


# The text travels in the environment and is never spliced into the script (#9).
TOAST_SCRIPT = (
    "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null; "
    "$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
    "[Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
    "$x = $t.GetElementsByTagName('text'); "
    "$x.Item(0).AppendChild($t.CreateTextNode($env:POLYCTL_TOAST_TITLE)) > $null; "
    "$x.Item(1).AppendChild($t.CreateTextNode($env:POLYCTL_TOAST_BODY)) > $null; "
    "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
    "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe')"
    ".Show([Windows.UI.Notifications.ToastNotification]::new($t))"
)


def desktop_notify(title, msg, cfg=None):
    """A desktop notification where the platform has one; never an exception (audit).

    On macOS the banner is keyflip's own app when keyflip is installed, and Script Editor's
    through `osascript` when it is not (NOTIFY-KEYFLIP). `osascript` exists only on macOS.
    Elsewhere its FileNotFoundError ended the cycle
    before the notice was recorded or the state saved. On Windows a toast is shown
    through PowerShell when the project's `toast` feature is on (#9); unverified on a
    Windows machine until the Windows lane runs it. Windows' own PowerShell comes from its
    system directory, never one the current directory holds (WINDOWS-NO-CWD-EXEC).
    """
    if sys.platform == "win32":
        from . import features as F
        shell = A.program_path("powershell") or A.program_path("pwsh")
        if not (cfg and F.enabled(cfg, "toast")) or not shell:
            return False
        try:
            done = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", TOAST_SCRIPT],
                                  capture_output=True, timeout=20,
                                  env=dict(os.environ, POLYCTL_TOAST_TITLE=str(title), POLYCTL_TOAST_BODY=str(msg)))
        except (OSError, subprocess.SubprocessError):
            return False
        return done.returncode == 0
    keyflip = A.runnable_binary("keyflip") if sys.platform == "darwin" else None
    if keyflip:
        return _keyflip_notify(keyflip, title, msg)
    osascript = A.program_path("osascript") if sys.platform == "darwin" else None
    if not osascript:
        return False
    title, msg = (str(part).replace('"', "'").replace("\\", "/") for part in (title, msg))
    try:
        subprocess.run([osascript, "-e", f'display notification "{msg}" with title "{title}"'],
                       capture_output=True, timeout=10)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _keyflip_notify(keyflip, title, msg):
    """One banner from keyflip's signed app, which has its own name, icon and notification permission; never an exception.

    Script Editor owns a banner `osascript` shows, so a click on it opens an empty window. An
    answer other than 0 - no app built, no permission - shows nothing and keyflip writes it to
    its own log; `osascript` is not tried after it, or the same alert would come from one name
    today and the other tomorrow. The caller records the notice either way.

    Title and body travel as arguments of their own, never in a script. A banner replaces the
    earlier one with the same title: the group is a digest, since keyflip refuses one with a
    space or a letter outside ASCII. keyflip is a node program and a launchd job's PATH may
    hold no node, so it gets child_path() behind its own directory.
    """
    title, msg = str(title).strip() or "polyctl", str(msg).strip()
    group = "polyctl/" + hashlib.sha256(title.encode("utf-8", "replace")).hexdigest()[:16]
    try:
        done = subprocess.run([keyflip, "notify", "send", "--title", title, "--body", msg or title, "--group", group],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=20, cwd=A.HOME,
                              env=dict(os.environ, PATH=os.path.dirname(keyflip) + os.pathsep + child_path()))
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def notify(title, msg, root=None, key=None, window=1800, audience=None, level=None,
           quiet_until=None, evidence=None, what=None, red_after=None):
    """Raise an alert at most once per window, and always record that we did.

    An explicit audience is a routing decision and is never inferred again from
    the title.  Title inference exists only for legacy callers that omit it.

    The watchdog runs every two minutes. A guard that notifies on each run turns
    a single ongoing condition into thirty alerts an hour, and a human who learns
    to swipe those away has effectively turned the alerting off — which is worse
    than not alerting, because everyone still believes it works.

    A condition that stands and can say what it is about passes `what`: it rings
    the desktop and the phone once for what it says, then climbs the ladder
    without ringing them again - red mails on its schedule - until it says
    something else. A window alone repeats: on 2026-09-17 "needs you" rang every
    ten minutes about one request nobody could answer (NOTICE-NOISE).

    A check whose own thresholds say when it is red passes `red_after`, the seconds an
    orange stands before the ladder rings it red; otherwise it is
    `alarms.red_after_minutes`. An unseen request is red at its red threshold, and an
    hour of orange mailed it two hours before that (NOISE-REPEATS).

    Recording happens either way. A suppressed alert is evidence too: a long run
    of them says the condition has held for a long time.
    """
    key = key or title
    if audience is None:
        audience = "human" if for_human(title) else "architect"
    if audience not in ("architect", "human"):
        raise ValueError("unknown notification audience: %s" % audience)
    dry_run = _DRY_RUN.get()
    resuming = _RESUME.get()
    # Architect-audience alerts are recorded and delivered through the mailbox and
    # the wake; they never use a human channel.
    if audience == "architect":
        if dry_run:
            print(f"DRY RUN: would record architect notice: {title}")
        elif root:
            A.record_notice(root, title, msg, sent=False, key=key, evidence=evidence)
        if resuming is not None:
            resuming["folded"].append({"key": key, "title": title, "msg": msg, "audience": audience})
        return False
    # The ladder: this is an orange (a person must act). Standing an hour, it
    # rings red and goes to mail — the channel people open when they wake up.
    project = (A.project_key(root) if root else "polyctl")
    if red_after is None:
        try:
            red_after = S.get(A.load_config(root) if root else None, "alarms.red_after_minutes") * 60
        except Exception:
            red_after = A.ALARM_RED_AFTER
    # Dry-run uses the same alarm state and calculation as a live cycle, but the
    # preview is deliberately not persisted.
    # A snoozed alarm is recorded, not rung: off the channels and off the ladder, so
    # it neither turns red nor mails until its snooze ends.
    snoozed = A.alarm_snoozed(project, key)
    if snoozed:
        until = time.strftime("%d %b", time.localtime(snoozed["until"]))
        if dry_run:
            print(f"DRY RUN: would hold {title}: snoozed until {until} by {snoozed.get('by')}")
        elif root:
            A.record_notice(root, title, f"{msg} [snoozed until {until}]", sent=False, key=key, evidence=evidence)
        return False
    ring, episode = A.alarm_touch(
        project, key, level or "orange", red_after=red_after, title=title,
        persist=not dry_run, quiet_until=quiet_until, evidence=evidence, what=what,
    )
    # After a silence the ladder still moves, so one condition keeps one alarm (#106), but
    # nothing rings on its own: the cycle's one resume notice names it (RESUME-QUIET).
    if resuming is not None:
        resuming["folded"].append({"key": key, "title": title, "msg": msg, "audience": audience, "ring": ring,
                                   "what": what})
        if dry_run:
            print(f"DRY RUN: would name in the resume notice: {title}")
        elif root:
            A.record_notice(root, title, f"{msg} [named in the resume notice]", sent=False, key=key,
                            evidence=evidence)
        return False
    if ring == "red" and episode.get("red_due"):
        if dry_run:
            print(f"DRY RUN: would send red e-mail: {title}")
        else:
            try:
                from . import email
                since = time.strftime("%d %b %H:%M", time.localtime(episode.get("first", time.time())))
                # The mail is worded in the project's language; its key is the same in any (LANGUAGE-OUTPUT).
                written = _written_in(root)
                body = (f"{msg}\n\n" + language.text(written, "alarm.standing", since=since,
                                                     count=episode.get("count", 1), project=root or "?")
                        + ("\n\n" + language.text(written, "alarm.evidence") + "\n"
                           + "\n".join(A.evidence_lines(evidence)) if evidence else ""))
                if email.send(f"{title}", body, root):
                    A.alarm_mailed(project, key, what=what)
                    if root:
                        A.record_notice(root, title, msg, sent=True, key="mail:" + key, evidence=evidence)
            except Exception:
                pass
    # Told once, with a known end and nothing new to say before it: record, do not ring.
    # A resume notice that named a red told it as a mail does (RESUME-QUIET).
    told = episode.get("red_sent") if episode.get("red_sent") is not None else episode.get("named_at")
    if told is not None and not episode.get("news") and time.time() < float(episode.get("quiet_until") or 0):
        until = time.strftime("%d %b %H:%M", time.localtime(float(episode["quiet_until"])))
        if dry_run:
            print(f"DRY RUN: would hold {title}: told once, quiet until {until}")
        elif root:
            A.record_notice(root, title, f"{msg} [told once; quiet until {until}]", sent=False, key=key, evidence=evidence)
        return False
    # Rung once for what it says, and saying nothing new: the ladder climbs, the channels stay quiet.
    if what is not None and episode.get("rang_at") is not None and not episode.get("news"):
        if dry_run:
            print(f"DRY RUN: would hold {title}: rung once and nothing new since")
        elif root:
            A.record_notice(root, title, f"{msg} [rung once; nothing new since]", sent=False, key=key,
                            evidence=evidence)
        return False
    if root and A.notice_recently_sent(root, key, window):
        if dry_run:
            print(f"DRY RUN: would suppress {ring} desktop/Telegram channels "
                  f"(recent notice): {title}")
        else:
            A.record_notice(root, title, msg, sent=False, key=key, evidence=evidence)
        return False
    if root and storm(root):
        if dry_run:
            print(f"DRY RUN: would suppress {ring} desktop/Telegram channels "
                  f"(alert storm): {title}")
        else:
            A.record_notice(root, title, msg, sent=False, key=key, evidence=evidence)
            if not A.notice_recently_sent(root, "storm", 3600):
                A.record_notice(root, f"{project}: alert storm", "12+ alerts in an hour; further ones "
                                "are recorded only — polyctl notices", sent=True, key="storm")
                desktop_notify(f"{project}: alert storm",
                               "12+ alerts in an hour; further ones recorded only (polyctl notices)")
        return False
    if dry_run:
        print(f"DRY RUN: would ring {ring} desktop/Telegram channels: {title}")
        return False
    safe = msg.replace('"', "'")[:200]
    try:
        channel_cfg = A.load_config(root) if root else None
    except Exception:
        channel_cfg = None
    # The message as written, as the resume notice is sent: it can name a report, and one stray
    # underscore in a name makes the phone refuse the whole message as markup (WAITING-ONE-ALARM).
    if not _ring(title, safe, channel_cfg, f"*{title}*\n{_markdown_plain(msg)}", root, level=ring):
        # Nobody saw it: not a ring, and not a sent row, which would keep the next one quiet for the window.
        if root:
            A.record_notice(root, title, f"{msg} [no channel showed it]", sent=False, key=key, evidence=evidence)
        return False
    A.alarm_rang(project, key, what=what)
    if root:
        A.record_notice(root, title, msg, sent=True, key=key, evidence=evidence)
    return True


def _ring(title, desktop_text, cfg, phone_text, root, level=None):
    """Ring the desktop, Telegram and ntfy; True when at least one of them says it showed or took the message.

    A channel that is not set up, is unreachable or has no permission is not a failure of the caller, but
    an alert none of them took was seen by nobody (NOTIFY-UNSEEN).
    """
    shown = bool(desktop_notify(title, desktop_text, cfg))
    try:
        from . import telegram
        shown = bool(telegram.send(phone_text, root)) or shown
    except Exception:
        pass                                # a phone being unreachable is not a failure
    try:
        from . import ntfy
        shown = bool(ntfy.send(phone_text, root, level=level)) or shown
    except Exception:
        pass
    return shown


def _written_in(root):
    """The project config a text for a person is worded from, for a caller that holds none (LANGUAGE-OUTPUT).

    Read from the file as it stands, without resolving a session as load_config does: only its
    `language` is wanted. None without a root, which is the machine's choice.
    """
    return A.project_config_document(root)["config"] if root else None


def touch_architect_quota(root, st, cfg=None):
    """Keep a standing architect-quota alarm alive until its reset window.

    ``notify`` touches the alarm episode before applying its desktop rate limit,
    so calling this on every watchdog cycle rings orange once, advances to red
    after the configured interval, and does not create a notification storm.
    Its words are in the project's language, and its key is not (LANGUAGE-OUTPUT).

    The one notice says when the wakes start again, and says it again only when that
    time moves (ARCHITECT-WAKE-QUOTA). Held quiet until the end it had named once it was
    mailed, the notice about a five-hour stop left a week's limit read after it untold.
    """
    until = st.get("arch_quota_until", 0)
    if until <= time.time():
        return False
    written = _written_in(root) if cfg is None else cfg
    text = (st.get("wake_error") or {}).get("text") or "architect quota exhausted"
    return notify(
        language.text(written, "alarm.architect-quota-title", project=A.project_key(root)),
        language.text(written, "alarm.architect-quota", error=text[:100], reset=reset_when(until)),
        root,
        key="architect-quota",
        window=6 * 3600,
        audience="human",
        quiet_until=until,
        what=f"until:{int(until)}",
    )


def reset_when(at, now=None):
    """When held wakes start again, as a person reads it: the clock time within a day, the date too beyond one.

    A weekly limit's end told as "04:00" reads as the coming night, days before the
    week is over (ARCHITECT-WAKE-QUOTA).
    """
    now = time.time() if now is None else now
    return time.strftime("%H:%M", time.localtime(float(at))) if float(at) - now < 86400 else _when(at)


def _announce_resolved(root, e):
    """Record an alarm that stopped being raised; never louder than the raise (#40).

    An episode ends when nothing has raised it for two hours, which is not proof the
    condition is gone: a check can stop running, or stop repeating itself. On
    2026-09-15 two episodes about credits that were still exhausted were announced
    "resolved" by e-mail. So the end is recorded as what it is, a red episode's end
    shows once on the desktop, and nothing goes to Telegram or e-mail.
    """
    title = f"{e.get('project', '')}: no longer raised — {e.get('key', '')}"
    msg = (f"stood {e.get('age_s', 0) // 60}m, raised {e.get('count', 1)}×"
           + ("; was red" if e.get("red_sent") else ""))
    was_red = bool(e.get("red_sent")) or e.get("ring") == "red"
    A.record_notice(root, title, msg, sent=was_red, key="resolved:" + e.get("key", ""))
    if not was_red:
        return
    try:
        desktop_notify(title, msg, A.load_config(root) if root else None)
    except Exception:
        pass


def storm(root, limit=12):
    """More than `limit` alerts sent in the last hour is a storm: the person has
    stopped reading them. Record, do not ring — except red, which still mails."""
    cut = time.time() - 3600
    sent = [n for n in A.notices(root, limit=400) if n.get("sent") and n.get("at", 0) > cut
            and not str(n.get("key", "")).startswith(("tg:", "mail:", "resolved:", "storm"))]
    return len(sent) >= limit


def state_path(root, record=True):
    key = A.project_key(root) if record else A.next_project_key(root)
    return os.path.join(STATE_DIR, A.project_file_name("watchdog-state", key))


def load_state(root):
    """The watchdog's state for a project: a fresh one when the file cannot be read or holds no JSON object.

    Every reader asks it for keys. A file of `null`, a list or a string - it is in ~/.polyctl, which an agent
    can write - was handed on as it was, and `polyctl status`, the MCP status tool and the cycle stopped on
    the first `.get` (STATE-SHAPE).
    """
    try:
        with open(state_path(root, record=False), encoding=UTF8) as fh:
            state = json.load(fh)
    except Exception:
        state = None
    return state if isinstance(state, dict) else {"attempts": 0, "last_nudge": 0, "last_size": 0}


def save_state(root, st):
    """Write the watchdog's state whole, or not at all (JOURNAL).

    It was written over in place: a kill -9, a power cut or a Ctrl+C mid-write left the file torn,
    a torn file reads as a fresh state, and the markers that a park was resumed, a report handed to
    a wake, a nudge counted were gone - the next cycle could resume or wake a second time. It is now
    replaced whole and synced, so a reader finds the state before the write or after it.
    """
    if _DRY_RUN.get():
        return
    from .storage import replace_file_durably
    os.makedirs(STATE_DIR, exist_ok=True)
    replace_file_durably(state_path(root), json.dumps(st, indent=2).encode(UTF8))


# How long a claimed wake or refill holds when nothing says how it went: the fifteen minutes a failed wake waits.
WAKE_LEASE = 900


def arch_alive(root, architect):
    """Is any configured architect turn currently alive?

    A remembered pid or lock can be reused after its process dies. Measure the
    configured binary and cwd again instead; this still prevents two headless
    watchdog helpers while releasing a dead one on the next scan. A wake the
    journal holds counts too: one cut off between its start and its record
    was a headless architect no record named (JOURNAL-2).
    """
    return A.architect_turn_present(root, architect) or _architect_step_under_way(root)


def _architect_step_under_way(root):
    """Whether a wake or refill the journal holds is still under way: claimed and not yet started, or its process
    alive and the one that started (JOURNAL-2)."""
    try:
        steps = J.under_way(A.project_file(root, "journal"), "architect")
    except Exception:
        return False
    for _, pid, start in steps:
        if pid is None:
            return True                    # started, or cut off starting: the lease says how long to believe it
        if _step_process_alive(pid, start):
            return True
    # Past its lease a step's process still holds while it is provably the one recorded: a long architect turn
    # cut off before it was registered is no record's but the journal's.
    try:
        steps = J.running(A.project_file(root, "journal"), "architect")
    except Exception:
        return False
    return any(_step_process_proven(pid, start) for _, pid, start in steps)


def _step_process_alive(pid, start):
    """Whether the process a step started still runs: its pid alive and its start the one recorded."""
    return bool(pid) and A._pid_alive(pid) and (start is None or A._process_start(pid) in (None, start))


def _step_process_proven(pid, start):
    """Whether the process a step started still runs, its start recorded and read again the same: past a lease
    an unreadable start proves nothing, and a reused pid never holds."""
    return bool(pid) and start is not None and A._pid_alive(pid) and A._process_start(pid) == start


def _close_deferred_done(root, st):
    """Close a deferral the work it waited for has since done: a wake or a nudge started after it (JOURNAL-4).

    Closed in the cycle after the work, not as the work starts: the notice a silence owes names what was
    deferred through it, and that notice is written after the wake in the same cycle.
    """
    done = {"wake": float(st.get("last_arch_wake") or 0), "nudge": float(st.get("last_nudge") or 0)}
    closed = []
    for row in A.deferred_open(root):
        if done.get(row.get("kind"), 0) >= _deferred_since(row):
            A.deferred_close(root, row["id"], "woken" if row.get("kind") == "wake" else "nudged")
            closed.append(row)
    return closed


def _deferred_since(row):
    """The earliest a start counts as after a deferral. A whole-second `at` was cut down to its second, and the
    deferral was written before the next second began: work from that second on is after it (JOURNAL-4-3). A
    fractional `at` is the moment itself, and only work strictly after it counts."""
    import math
    at = row.get("at") or 0
    return float(at) + 1.0 if isinstance(at, int) else math.nextafter(float(at), math.inf)


def _claim_step(root, step):
    """Whether this cycle may start `step`; where the journal cannot be read, it may, as before it (JOURNAL-2).

    A step whose process has ended holds nothing: a wake that failed is retried after its fifteen minutes, as
    the wake's own record says, whatever its lease. Only one cut off before its start was written, or one
    still running, holds its key.
    """
    path = A.project_file(root, "journal")
    try:
        current = J.step(path, step)
        if current and current["state"] == "started":
            if _step_process_proven(current["pid"], current["start"]):
                return False                       # its process still runs: it holds its key past its lease
            if not _step_process_alive(current["pid"], current["start"]):
                J.finished(path, step, "ended")
        return J.claim(path, step, "architect", WAKE_LEASE)
    except Exception as exc:
        print(f"the journal could not be read ({type(exc).__name__}); starting {step} on the process scan alone")
        # Failing open is meant - a broken journal must not stop every wake - and a person is told that two
        # wakes are now kept apart by the process scan alone (JOURNAL-2-2), unless the telling fails too: the step
        # starts whatever the alarm does (JOURNAL-2-3).
        try:
            notify(f"{A.project_key(root)}: the watchdog's journal cannot be written",
                   f"{type(exc).__name__}: {exc}. Wakes and refills start on the process scan alone until it can.",
                   root, key="journal-unwritable", window=6 * 3600, audience="human")
        except Exception as told:
            print(f"the journal's alarm could not be raised ({type(told).__name__})")
        return True


def _adopt_started_steps(root):
    """Register the architect a cut-off cycle started and never registered: the journal holds its pid and start.

    Unregistered, it was no helper - the implementer's checks counted it as a turn in this tree and reaped it
    as a hung one - and past its lease a second wake started beside it (JOURNAL-2).
    """
    try:
        steps = J.running(A.project_file(root, "journal"), "architect")
    except Exception:
        return
    helpers = A.helper_pids(root, "architect")
    for _, pid, start in steps:
        if pid not in helpers and _step_process_proven(pid, start):
            A.helper_register(root, pid, "architect")
            print(f"the architect pid {pid} a cut-off cycle started is registered now")


def _record_start(root, step, pid):
    """The pid and start of a step's process, written the moment it has one (JOURNAL-2)."""
    try:
        J.started(A.project_file(root, "journal"), step, pid, A._process_start(pid, refresh=True))
    except Exception as exc:
        print(f"the journal did not take the start of {step} ({type(exc).__name__}); the process scan stands in")


def _logs_written(root):
    """The spawn logs a process an earlier cycle started may still write, each left whole until it ends (JOURNAL-3-2).

    Every spawn is made inside a cycle, under the cycle's lock, after the logs were bounded: what may write
    one as it is bounded is a turn or a wake an earlier cycle started. Where that cannot be told, none of
    the three is trimmed this cycle. A turn is the one the state names, or any unattended turn in this tree:
    a cycle cut off between starting a turn and recording it left one no state names, which the process
    scan that keeps a second turn from starting beside it still finds (JOURNAL-3-3).
    """
    key = A.project_key(root)
    log = lambda what: os.path.join(STATE_DIR, A.project_file_name(what, key))     # noqa: E731
    try:
        cfg = A.load_config(root)
        impl = cfg.get("implementer") or {}
        turn = child_alive(load_state(root)) or bool(
            impl and A.agent_pids(root, A.load_adapter(impl.get("adapter", ""), root), headless_only=True))
        busy = {log("nudge-log")} if turn else set()
        if arch_alive(root, cfg.get("architect") or {}):
            busy |= {log("escalate-log"), log("refill-log")}
        return busy
    except Exception:
        return {log("nudge-log"), log("escalate-log"), log("refill-log")}


def child_alive(st):
    """Is the turn we last started still running?

    A transcript mtime cannot answer this. A turn retrying a provider 5xx sits in
    backoff writing nothing, which looks exactly like a turn that ended — and
    nudging then starts a SECOND turn on the same session id. Two turns editing
    one tree produce a half-finished refactor: one renames a field, the other
    still calls the old name, and the build breaks in a way neither writer can
    attribute to itself. Ask the OS instead of inferring from a file.
    """
    pid = st.get("child_pid")
    if not pid:
        return False
    # A bare pid can be reused by an unrelated process, and os.kill(pid, 0) sends
    # CTRL_C_EVENT on Windows. Liveness comes from the portable probe, identity from
    # the start recorded when the turn was spawned.
    if not A._pid_alive(pid):
        return False
    started = st.get("child_start")
    now = A._process_start(pid) if started is not None else None
    if now is not None:
        return now == started
    # No start was read when the turn was spawned, so the pid alone speaks for it, and a pid another process
    # was given since kept the refill waiting for good. It is believed for as long as a turn may run
    # (CYCLE-SAFETY-2). So is a turn whose start cannot be read now: a table the platform could not read
    # holds none, and the turn read as ended while its pid ran (WINDOWS-TABLE-CLOSED).
    return time.time() - float(st.get("last_nudge") or 0) < UNVERIFIED_CHILD_SECONDS


# How long a turn whose start could not be read is taken to be running while its pid is (CYCLE-SAFETY-2).
UNVERIFIED_CHILD_SECONDS = 6 * 3600


def provider_degraded(root, window=900):
    """A provider-side failure in the *most recent* nudge, recent enough to hold.

    An exhausted quota and an outage both silence the agent, but only one of them
    is fixed by nudging. Naming it here keeps "the model is down" from being
    reported — and retried — as "the agent is stuck".

    Scope it to the last nudge attempt, not the whole file. The log is
    append-only, so an hour-old outage stays in it forever, and a check that
    merely greps the tail keeps firing long after the provider recovered — which
    blocks every later nudge and costs exactly the time this guard was added to
    save. Read only what came after the last `=== <time> nudge ===` marker, and
    only if that marker itself is inside the window.
    """
    key = A.project_key(root)
    p = os.path.join(STATE_DIR, A.project_file_name("nudge-log", key))
    if not os.path.exists(p):
        return None
    try:
        size = os.path.getsize(p)
        with open(p, errors="replace", encoding=UTF8) as fh:
            fh.seek(max(0, size - 400_000))
            tail = fh.read()
    except OSError:
        return None
    marks = list(re.finditer(r"=== (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) nudge ===", tail))
    if not marks:
        return None
    last = marks[-1]
    try:
        at = time.mktime(time.strptime(last.group(1), "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return None
    if time.time() - at > window:
        return None                       # the last attempt is old news
    # Only the *end* of the segment counts. A 5xx the turn recovered from is
    # history: this log had one at line 130 of 242, with a hundred lines of real
    # work after it. Blocking on that would stand the watchdog down for fifteen
    # minutes because of an error the agent had already handled.
    segment = tail[last.end():].strip().split("\n")[-30:]
    end = "\n".join(segment)
    for marker in ("MODEL_TEMPORARILY_UNAVAILABLE", "ThrottlingException",
                   "ServiceUnavailableException", "InternalServerException",
                   "experiencing a high volume of traffic"):
        if marker in end:
            return marker
    return None


def architect_command(root, cfg, prompt):
    """Prepare a wake or refill before asking any program its version (ARCH-PROBE-ORDER).

    The notice holder and doctor checked without the session and prompt values, so they ran version probes and
    held notices for a wake that refused to start. All four callers use this order and these values; a refusal
    returns (None, code, reason), a command (prepared, None, None). Preparation starts no program.
    """
    arch = cfg.get("architect") or {}
    template = arch.get("argv") or []
    if not template:
        return None, "no-architect", "no architect is configured"
    sess, withheld = A.session_to_resume(cfg, "architect")
    if "{session}" in " ".join(template) and not sess:
        return None, "session-unresolved", f"architect session not resolvable ({withheld})"
    # Keep the adapter's pinned mode, rewritten grants and prompt channel in every caller's check
    # (ARCH-PROBE-ORDER).
    template, pinned = A.pinned_argv(A.admit_rewrites(template)[0], "architect")
    plan, refused = A.prompt_plan(template, prompt, A.block_adapter(arch), detached=True)
    if refused:
        return None, "prompt-refused", f"the architect's prompt cannot be handed over: {refused}"
    argv = [x.replace("{prompt}", prompt).replace("{session}", sess or "") for x in plan["argv"]]
    search = child_path()
    held = turn_hold(root, cfg, "architect")
    if held:
        return None, "held", held
    values = {"session": sess, "prompt": arch.get("prompt")}
    refused = A.turn_refusal("architect", A.block_adapter(arch), argv, root=root, search=search, values=values,
                             resolved=argv[0] if os.path.isabs(argv[0]) else None, prompt=prompt)
    if refused:
        return None, "refused", refused
    return {"argv": argv, "session": sess, "plan": plan, "pinned": pinned, "values": values,
            "search": search, "path": A.outside_repository(search, root)}, None, None


def architect_hold_reason(root, cfg, adapter, st, found=None, now=None):
    """May a notice be held for the architect? {"holdable", "code", "reason"}.

    A notice addressed to the architect reaches no person, so holding it is honest
    only when an architect is going to read it: a wake already in flight, or one
    this cycle will start. The rule this replaces held whenever an architect argv
    was configured, and on 2026-09-14 seven notices in a row sat held behind
    "architect will be woken" while the only architect was an interactive session
    that acts when someone prompts it.

    Built from the predicates the wake in escalate() uses; once its command is
    accepted, resolving it asks candidates their version (ARCH-PROBE-ORDER).
    Blockers are checked before in-flight wakes, so a wake that has already
    failed is never counted as one that is coming.

    `adapter` is the one the quota is read through, A.metered_adapter's (TRIAGE-HIGHS).
    """
    from . import features as F
    now = now or time.time()
    arch = cfg.get("architect") or {}
    argv = arch.get("argv") or []

    def no(code, reason):
        return {"holdable": False, "code": code, "reason": reason}

    if not argv:
        return no("no-architect", "no architect is configured")
    try:
        present = A.architect_present(root, arch)
    except TableUnreadable as exc:
        # No wake starts beside a process nobody could see, so a person is told what waits (WINDOWS-TABLE-CLOSED).
        return no("process-table", f"{exc}, so no architect is woken")
    if present:
        return no("interactive", "the architect session is interactive and acts only when someone prompts it")
    if not F.enabled(cfg, "architect_wake"):
        return no("wake-off", "architect wakes are switched off")
    if not quota_ok(adapter):
        return no("no-quota", "there is no quota headroom to wake the architect")
    if st.get("arch_quota_until", 0) > now:
        return no("quota-block", "the architect is at quota until " + reset_when(st["arch_quota_until"], now))
    try:
        running = arch_alive(root, arch)
    except TableUnreadable as exc:
        return no("process-table", f"{exc}, so no architect is woken")
    if running:
        return {"holdable": True, "code": "wake-running", "reason": "an architect wake is already running"}
    provider = A.provider_of(argv)
    left, reserve = A.window_headroom(provider)
    urgent = any(item.get("kind") == "decision-requested" for item in (found or []))
    if left is not None and left < reserve and not urgent:
        return no("window-reserve", f"the machine's {provider} window has {left}% left, below the {reserve}% reserve")
    command, code, stopped = architect_command(root, cfg, language.text(cfg, "prompt.wake"))
    if stopped:
        return no(code, stopped)
    resolved, ver = A.resolve_binary(command["argv"][0], path=command["path"])
    if not resolved:
        return no("binary-missing", f"{argv[0]} cannot be found")
    key = A.project_key(root)
    err = wake_error(os.path.join(STATE_DIR, A.project_file_name("escalate-log", key)))
    if err and err.get("kind") == "binary" and err.get("binary") == f"{resolved} {ver}" \
            and now - (st.get("wake_error") or {}).get("at", 0) < 6 * 3600:
        return no("binary-failed", f"the last wake failed with this binary: {err.get('text', '')[:80]}")
    if now - st.get("last_arch_wake", 0) < 900:
        return {"holdable": True, "code": "recent-wake",
                "reason": f"the architect was woken {int((now - st.get('last_arch_wake', 0)) / 60)}m ago"}
    return {"holdable": True, "code": "wakeable", "reason": "architect will be woken"}


def escalate(root, cfg, adapter, age, args, st, told=None):
    """Hand every judgement call to the architect, once per condition per hour.

    The watchdog is good at mechanical questions and bad at everything else. Its
    worst failures came from answering the second kind anyway: a provider outage
    read as a stuck agent, a hung process read as a live writer, a finished slice
    read as work in progress. Each was defensible from the one signal it had and
    wrong given the others.

    So it reports instead. Facts go to the mailbox where they persist; the
    architect is woken only if one is configured, because a report nobody reads is
    not an escalation.

    `told`, when given, collects the reports an alarm to a person stands for this cycle, so
    the unseen check does not ring them under a second key (CATCHUP-POLISH).
    """
    # A wake retried after a failed one is told once it is known not to have failed (NOISE-REPEATS).
    tell_retried_wake(root, cfg, st, dry_run=args.dry_run)
    # The architect we spawned resumes with this repo as its cwd, so it reads as a
    # second turn to the process check. We know its pid; exclude it and our own
    # rather than making the detector guess.
    found = A.anomalies(root, cfg, adapter, age, args.idle_minutes * 60,
                        exclude_pids={st.get("arch_pid"), os.getpid()})
    # A wake spends the quota the package's adapter reads by its own command; `adapter`, as every layer loads it,
    # says only how the transcript reads (TRIAGE-HIGHS).
    metered = A.metered_adapter(cfg)

    # A second turn is a hazard only if it persists. A real concurrent writer runs
    # for minutes; a gate helper, a `polyctl` call or a one-shot process blinks in and
    # out and trips a single-scan check for one cycle. Require the same extra roots
    # on two consecutive scans before flagging.
    prev_roots = set(st.get("last_roots") or [])
    seen_several = False
    kept = []
    for a in found:
        if a["kind"] == "several-turns-active":
            seen_several = True
            roots = set(a.get("roots") or [])
            st["last_roots"] = list(roots)
            if len(roots) < 2 or not (roots & prev_roots):
                print(f"several turns seen once ({sorted(roots)}); waiting for a "
                      f"second scan before flagging")
                continue
        kept.append(a)
    if not seen_several:
        st["last_roots"] = []
    save_state(root, st)
    found = kept
    if not found:
        return False

    woke = False
    project = A.project_key(root)
    hold = None
    standing = {}
    asked = {decision.get("id"): decision for decision in A.decisions(root, "open")}
    for a in found:
        key = f"anomaly:{a['kind']}"
        # A handed decision must not suppress the next decision's report (TRIAGE-3-MEDIUM).
        if a.get("key") and a["key"] != "implementer":
            key += ":" + str(a["key"])
        # An open decision reaches a person under its own alarm, `decision-open:<id>`, which names its
        # question and rings whatever the architect does (#20); it is not told as "needs you" as well.
        decision = asked.get(a.get("key")) if a["kind"] == "decision-requested" else None
        alarm = f"decision-open:{decision['id']}" if decision else key
        window = 600 if a["kind"] == "decision-requested" else 3600
        if a["kind"] == "report-waiting" and not open_work(cfg, root):
            continue                     # nothing is stuck; it can wait for a human
        # Grouped implementer reports share an alarm; individual decisions and reviews each
        # speak under their own key, so an earlier instance cannot hold the next (TRIAGE-3-MEDIUM).
        standing.setdefault(alarm, a)
        # Suppression is read-only and therefore part of explain's decision path.
        # A dry-run must not claim it would write a report that a live cycle would
        # suppress; it merely skips the suppressed-notice ledger write.
        # An architect-audience notice is recorded unsent, so a check on sent rows
        # never held and the same anomaly wrote a row every cycle (#69). Any row
        # inside the window stops the repeat; the report and that row are the record.
        if A.notice_recently_recorded(root, key, window):
            if args.dry_run:
                print(f"DRY RUN: would suppress anomaly {a['kind']} "
                      f"(reported within {window}s)")
            continue
        if args.dry_run:
            print(f"DRY RUN: would report anomaly {a['kind']} to the architect")
            woke = True
            continue
        name = A.write_report(root, cfg, a["kind"], a["facts"], key=a.get("key"))
        # Say what actually happened. "reported to the architect" was untrue
        # whenever no architect was configured or startable, and a notification
        # that overstates its own effect is how a gap stays invisible.
        # Hold for the architect only when a wake is actually coming; decided from the
        # wake's own predicates, not from whether an argv is configured.
        hold = hold or architect_hold_reason(root, cfg, metered, st, found)
        if hold["holdable"]:
            notify(f"{project}: anomaly", f"{a['kind']} — {hold['reason']}", root,
                   key=key, window=window, audience="architect")
        elif decision:
            # Its own check rings it once it has waited `decisions.human_after_minutes`; before that, and
            # with no architect to act, it rings from here. A raise inside the window is not repeated.
            if not A.notice_recently_recorded(root, alarm, window):
                ring_decision(root, project, decision, why=hold["reason"])
        else:
            # What stands is what waits: rung once, it climbs to red without ringing again
            # until another request waits. A quota block names its own end (NOTICE-NOISE).
            # It names the reports, since when and why nobody is woken: with wakes off it
            # is the only alarm for them (WAITING-ONE-ALARM).
            notify(f"{project}: needs you",
                   f"{anomaly_waits(root, cfg, a)} — no architect will act on it: {hold['reason']}", root,
                   key=key, window=window, audience="human", what=anomaly_subject(a),
                   quiet_until=st.get("arch_quota_until") if hold["code"] == "quota-block" else None)
        print(f"anomaly {a['kind']}: {'reported as ' + name if name else 'already reported'}")
        woke = True
    if not args.dry_run and told is not None and standing:
        # An anomaly no architect will act on reaches a person as "needs you", and stands for the
        # requests it groups whether or not its window let it ring this cycle (CATCHUP-POLISH).
        # A dry cycle delivered no alarm: checking its coverage prepared and probed a wake before
        # building the implementer's nudge (ARCH-PROBE-ORDER-2).
        hold = hold or architect_hold_reason(root, cfg, metered, st, found)
        if not hold["holdable"]:
            told.update(name for anomaly in standing.values() for name in anomaly.get("reports") or [])
    arch = cfg.get("architect") or {}

    # Wake on durable state, not on the moment of detection. The notification
    # throttle exists so a human is not rung every two minutes; using it to gate
    # the wake as well meant the architect was only ever started on an anomaly's
    # *first* sighting, and a single suppressed cycle lost it for good. What
    # actually matters is whether a report is still sitting unprocessed — the
    # mailbox is the state, the notification is only a bell.
    # Same exclusion as the anomaly scanner: the watchdog's own reports are
    # addressed to the architect but are not themselves reports awaiting the
    # architect, and counting them here re-woke it endlessly on its own output.
    # Addressed by role, never by an actor's name, and the watchdog's own anomaly
    # reports count: an anomaly nobody is woken for is not escalated (#69). What
    # keeps them from re-waking the architect on its own output is the handed set
    # below, not their names. The architect's notes to itself wake nobody (#18).
    pending = [m for m in A.mailbox(root, cfg["mailbox"])
               if A.to_architect(m, cfg) and not A.from_architect(m, cfg)]
    # Closing the loop out loud: an alert that says a thing was detected, with no
    # later word on whether anything came of it, is what makes someone check by
    # hand — which is the work the alert was supposed to save.
    if st.get("arch_pending") and not pending:
        if args.dry_run:
            print(f"DRY RUN: would announce {st['arch_pending']} completed architect report(s)")
        else:
            _tell_phone(root, language.text(cfg, "watchdog.architect-done", n=st["arch_pending"]))
            st["arch_pending"] = 0
            save_state(root, st)
    elif pending and not args.dry_run:
        st["arch_pending"] = len(pending)
    last_wake = st.get("last_arch_wake", 0)
    # Wake on the durable state (#69). A report is owed a wake until one that did
    # not fail has been handed it; comparing its time with the last wake dropped it
    # for good whenever that wake died at once. A wake whose log shows a transport
    # failure hands nothing back. A model's own prose saying "Error:" does not count.
    handed = dict(st.get("handed") or {})
    if handed and wake_failed(wake_error(os.path.join(STATE_DIR, A.project_file_name("escalate-log", project))),
                              last_wake):
        handed = {}
    mtimes = {}
    for m in pending:
        try:
            # Whole seconds missed a report rewritten in the same second it was handed (TRIAGE-3-LOW).
            info = os.stat(os.path.join(root, cfg["mailbox"], m))
            mtimes[m] = [info.st_mtime_ns, info.st_size]
        except OSError:
            continue                  # acknowledged while this cycle ran
    stale = [m for m in pending if m in mtimes and handed.get(m) != mtimes[m]]
    if not args.dry_run and handed != (st.get("handed") or {}):
        st["handed"] = {m: t for m, t in handed.items() if m in mtimes}
        save_state(root, st)
    woke = bool(stale)
    # What waits, as the notices below name it: the newest report that asks, not the watchdog's
    # echo of it. A person is told again when it changes (NOTICE-NOISE).
    waiting = max(stale, key=lambda m: (not A.from_watchdog(m), mtimes.get(m, 0), m)) if stale else None
    if woke and time.time() - last_wake < 900:
        print(f"{len(stale)} unhandled report(s), but the architect was woken "
              f"{int((time.time() - last_wake) / 60)}m ago")
        woke = False

    # Waking spends a turn on the same provider the implementer uses, so a report
    # that could have waited must not burn the window the implementer needs.
    if woke and arch.get("argv") and not quota_ok(metered):
        print("reports pending, but no quota headroom to wake the architect")
        # One handoff for what waits: the same note went to the phone again every hour the
        # architect could not be woken, with nothing new in it (NOTICE-NOISE).
        if not args.dry_run and st.get("handoff_for") != waiting and time.time() - st.get("last_handoff", 0) > 3600:
            try:
                exe = A.program_path("polyctl", path=child_path())
                if exe:
                    subprocess.run([exe, "-C", root, "handoff", "--reason",
                                    language.text(cfg, "watchdog.handoff-no-wake")] + _handoff_quiet(),
                                   capture_output=True, timeout=120)
                    st.update(last_handoff=time.time(), handoff_for=waiting)
                    save_state(root, st)
            except Exception:
                pass
        woke = False

    # Wake into absence, never alongside. A live architect does not need a copy of
    # itself: the copy inherits the conversation in progress and continues that
    # rather than the triage it was started for.
    if woke and A.architect_present(root, arch):
        print("reports pending, but the architect is already at the keyboard")
        # Suppressing the wake must not silence the reports (#23): the session acts
        # when someone prompts it, so tell that someone. One condition rings one alarm (#106): a
        # report an anomaly stands for is that anomaly's, which names it and says the session is
        # interactive, and telling it here as well mailed one request twice on every red repeat.
        # This alarm names the rest, as reports-no-wake does with wakes off, and rings again when
        # another report waits (NOISE-REPEATS).
        hold = hold or architect_hold_reason(root, cfg, metered, st, found)
        named = set() if hold["holdable"] else anomaly_reports(standing.values(), stale)
        rest = [m for m in stale if m not in named]
        if told is not None:
            told.update(rest)
        if named:
            print(f"{len(named)} report(s) named by the alarm of the anomaly they stand for; "
                  f"{len(rest)} other(s) alarmed here")
        if rest and not args.dry_run:
            # The report that asks, not the watchdog's echo of it written this cycle: mtimes are whole
            # seconds, so the echo won only when the cycle crossed a second.
            newest = max(rest, key=lambda m: (not A.from_watchdog(m), mtimes.get(m, 0), m))
            notify(f"{project}: reports wait for the architect",
                   f"{waiting_reports(root, cfg, rest, newest)} — the architect session is interactive and "
                   f"reads {'it' if len(rest) == 1 else 'them'} when prompted",
                   root, key="present-pending", window=3600, audience="human", what=newest)
        woke = False
    from . import features as F
    if woke and not F.enabled(cfg, "architect_wake"):
        print("reports pending; architect_wake feature is off — recorded and alarmed, not woken")
        # One condition rings one alarm, whoever sees it (#106). A report an anomaly stands for -
        # the request it groups, or the watchdog's own report of it - is already a person's
        # "needs you", which names it and says why nobody is woken; ringing it here too sent a
        # day's red mail about one request twice. This alarm names the rest: a report that asks
        # nothing while no work is open, a lead, an anomaly's report whose condition has ended.
        # With wakes off no anomaly is held for the architect, so every standing one reached a
        # person (WAITING-ONE-ALARM).
        hold = hold or architect_hold_reason(root, cfg, metered, st, found)
        named = set() if hold["holdable"] else anomaly_reports(standing.values(), stale)
        rest = [m for m in stale if m not in named]
        if told is not None:
            told.update(rest)
        if named:
            print(f"{len(named)} report(s) named by the alarm of the anomaly they stand for; "
                  f"{len(rest)} other(s) alarmed here")
        if rest:
            newest = max(rest, key=lambda m: (not A.from_watchdog(m), mtimes.get(m, 0), m))
            notify(f"{project}: needs you",
                   f"{waiting_reports(root, cfg, rest, newest)} — no architect will act on "
                   f"{'it' if len(rest) == 1 else 'them'}: {hold['reason']}",
                   root, key="reports-no-wake", window=3600, audience="human", what=newest)
        woke = False
    if woke:
        provider = A.provider_of(arch.get("argv"))
        left, reserve = A.window_headroom(provider)
        urgent = any(a.get("kind") == "decision-requested" for a in (found or []))
        if left is not None and left < reserve and not urgent:
            print(f"reports pending, but the machine's {provider} window has {left}% left (< reserve {reserve}%); not waking")
            woke = False
    if woke and arch_alive(root, arch):
        print("reports pending, but an architect wake is already running")
        woke = False
    if woke and arch.get("argv") and not args.dry_run:
        prompt = language.text(cfg, "prompt.wake")
        command, code, stopped = architect_command(root, cfg, prompt)
        if stopped:
            print(f"{stopped}; not waking the architect")
            if code == "refused":
                tell_turn_refused(root, "architect", stopped)
            return woke
        sess, plan, pinned = command["session"], command["plan"], command["pinned"]
        argv, search = command["argv"], command["search"]
        resolved, ver = A.resolve_binary(argv[0], path=command["path"])
        key = A.project_key(root)
        log_path = os.path.join(STATE_DIR, A.project_file_name("escalate-log", key))
        # Read what the previous wake said before starting another. Same binary,
        # same error, less than six hours old: the human has been told, and a
        # retry is the forty-first identical failure.
        err = wake_error(log_path)
        if resolved and err:
            text, used, when, kind = err["text"], err["binary"], err["when"], err["kind"]
            # The log merges the model's prose with its errors; mask before it is kept or sent.
            text = A.redact(text)
            prev = st.get("wake_error") or {}
            fresh = prev.get("text") != text or prev.get("binary") != used or prev.get("when") != when
            if fresh:
                st["wake_error"] = {"at": time.time(), "text": text, "binary": used,
                                    "when": when, "kind": kind}
                if kind == "quota":
                    # The architect is paused, not broken. Wait for the window, tell
                    # the human once (orange), and remember that the desktop app may
                    # resume the session itself when its auto-continue is on. The window's
                    # end is read as the implementer's quota handling reads it (ARCHITECT-WAKE-QUOTA).
                    until = architect_quota_until(err, argv)
                    if until:
                        st["arch_quota_until"] = until
                        A.deferred_append(root, "wake", reason="architect quota", until=until)
                save_state(root, st)
                # notify records the notice; a row written first under the same key
                # made notify's own rate limit swallow the ring (#69).
                if kind == "quota":
                    touch_architect_quota(root, st, cfg)
                else:
                    # Every retry reads a failure with a new time, so a window alone rang the same 529
                    # again every six hours: rung once for what it says, a new failure is told (NOISE-REPEATS).
                    notify(language.text(cfg, "alarm.wake-failed-title", project=key),
                           language.text(cfg, "alarm.wake-failed", kind=kind, error=text[:110], binary=used or "?"),
                           root, key="architect-wake-failed",
                           window=6 * 3600, audience="human", what=wake_failure_told(err))
            same = used == f"{resolved} {ver}"
            if kind == "binary" and same and time.time() - (st.get("wake_error") or {}).get("at", 0) < 6 * 3600:
                print(f"architect wake failed with this same binary ({used}); not retrying: {text[:90]}")
                resolved = None
            elif kind == "quota" and st.get("arch_quota_until", 0) > time.time():
                print(f"architect at quota until {reset_when(st['arch_quota_until'])}; not waking")
                resolved = None
            elif kind == "session":
                # A dead session id: resume a different one or none. Setting the config
                # back to auto after argv was built resumed the same dead session (#69).
                dead = st.get("arch_session")
                if sess and (sess == dead or sess in text):
                    other = A.resolve_session(root, cfg, "architect", avoid={sess})
                    found = other["session"] if other["trusted"] else None
                    if found and found != sess and found not in text:
                        sess = found
                        if other["record"]:
                            A.record_session(root, "architect", other)
                        argv = [x.replace("{prompt}", prompt).replace("{session}", sess)
                                for x in plan["argv"]]
                        print(f"last wake resumed a dead session; resuming {sess[:12]} instead")
                    else:
                        print("last wake resumed a dead session and no other session was found; not waking")
                        resolved = None
        if resolved and st.get("arch_quota_until", 0) > time.time():
            print(f"architect at quota until {reset_when(st['arch_quota_until'])}; not waking")
            resolved = None
        # The command a wake starts runs the harness of an adapter the package ships, with no grant beyond the one polyctl
        # composes from it, before anything is spent on it (TURN-ARGV).
        refused = A.turn_refusal("architect", A.block_adapter(arch), argv, root=root, resolved=resolved,
                                 search=search, values=dict(command["values"], session=sess), prompt=prompt) if resolved else None
        if refused:
            print(f"{refused}; not waking the architect")
            tell_turn_refused(root, "architect", refused)
            resolved = None
        if resolved and not args.dry_run:
            # An exhausted window is rotated through keyflip first, when it may be (#32).
            headroom = A.rotate_if_exhausted(cfg, argv, "architect")
            if not headroom["ok"]:
                print(f"{headroom['text']}; not waking the architect")
                notify(f"{key}: no headroom", headroom["text"] + " — a person decides", root,
                       key=f"no-headroom:{headroom['provider']}", window=6 * 3600, audience="human")
                resolved = None
        # Read after the rotation, which can wait minutes on keyflip, as the nudge and the refill read it (JOURNAL-6).
        held = A.hold_state(root)
        if resolved and held:
            print(f"held by {held.get('by')} since this cycle began; not waking the architect")
            resolved = None
        # The architect's harness reads its hooks, plugins and instructions from this tree, as late as the hold
        # is read (HARNESS-CONFIG), and its command is the one a person accepted (TURN-ARGV).
        unseen = (harness_config_hold(root) or turn_hold(root, cfg, "architect")) if resolved else None
        if unseen:
            print(f"{unseen}; not waking the architect")
            resolved = None
        if resolved:
            argv[0] = resolved
            if not record_pinned(root, pinned):
                return woke
            given, refused = A.prompt_input(plan, root, argv)
            if refused:
                print(f"the architect's prompt cannot be handed over: {refused}; not waking")
                return woke
            # A wake after one that failed in the last day is a retry: it was the same line to the phone
            # every fifteen minutes while a transport kept failing, and none of them was a woken architect.
            retried = wake_failed(err, last_wake) and time.time() - float(err.get("at") or 0) < 24 * 3600
            # Claimed before its process starts, under the session and the reports it is handed (JOURNAL-2).
            step = "wake:{}:{}".format(sess or "new", A.hashlib.sha256("\n".join(sorted(pending)).encode(UTF8))
                                       .hexdigest()[:12])
            if sess and A.session_in_use(sess, arch):
                print(f"the architect's session {sess} is resumed by a running process already; not waking")
                return woke
            if not _claim_step(root, step):
                print("a wake for these reports was started and is not known to have ended; not waking again")
                return woke
            os.makedirs(STATE_DIR, exist_ok=True)
            with open(log_path, "a", encoding=UTF8) as log:
                log.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} escalate {resolved} {ver} ===\n")
                log.flush()
                # stdin must be closed, not inherited. A detached child holding a
                # pipe or tty it will never read can wait forever for an EOF that
                # never comes: alive, silent, producing nothing. That is the exact
                # shape of the first architect wake — over a minute, no output —
                # and very likely of the fifteen agent processes this project
                # found accumulated in one repository. A prompt handed over on
                # standard input is a file, which ends.
                try:
                    proc = subprocess.Popen(given["argv"], cwd=root,
                                            env=dict(os.environ, PATH=search, POLYCTL_ROLE="architect"),
                                            stdin=subprocess.DEVNULL if given["stdin"] is None else given["stdin"],
                                            stdout=log, stderr=subprocess.STDOUT,
                                            start_new_session=True)
                finally:
                    A.release_prompt(given)
            _record_start(root, step, proc.pid)
            st["arch_pid"] = proc.pid
            st["last_arch_wake"] = time.time()
            st["handed"] = {m: mtimes[m] for m in pending if m in mtimes}
            st["arch_session"] = sess
            st.pop("wake_retry", None)
            if retried:
                # Told by tell_retried_wake once a later cycle reads that it did not fail (NOISE-REPEATS).
                st["wake_retry"] = {"at": st["last_arch_wake"], "pid": proc.pid, "reports": len(stale)}
            A.helper_register(root, proc.pid, "architect")   # a judge, not a writer
            A.acquire_architect(root, proc.pid, "watchdog wake")   # one judge at a time
            save_state(root, st)
            A.emit_event(root, "wake", {"why": "reports", "reports": len(stale), "pid": proc.pid,
                                        "retried": True if retried else None})
            if retried:
                print(f"retried the architect's wake (pid {proc.pid}); the phone hears of it once it has not failed")
            else:
                _tell_phone(root, language.text(cfg, "watchdog.architect-woken", n=len(stale), pid=proc.pid))
                print(f"woke the architect (pid {proc.pid}) to judge it")
    return woke


def anomaly_subject(anomaly):
    """What an anomaly is about, for the ladder: the report, decision or review it names, never an age (NOTICE-NOISE).

    A fact such as "returned 34m ago" changes every cycle; what waits changes only when
    something new waits, and that is when a person is told again.
    """
    for fact in anomaly.get("facts") or []:
        wrote = re.search(r"wrote\s+(\S+\.md)", str(fact))
        if wrote:
            return f"{anomaly.get('kind')}:{wrote.group(1)}"
    return f"{anomaly.get('kind')}:{anomaly.get('key') or ''}"


def waiting_reports(root, cfg, names, newest=None):
    """Which reports wait and since when, as a person reads it (WAITING-ONE-ALARM).

    One report by its name, several by their count and the newest. Since when is the oldest
    report's own time - the stamp its name carries, else its file's - never its alarm's: an
    alarm starts again after a resume, and the request under it may have waited for weeks.
    """
    box = cfg.get("mailbox", "agent-mail")
    times = []
    for name in names:
        try:
            times.append(A._name_time(name) or os.path.getmtime(os.path.join(root, box, name)))
        except OSError:
            continue                  # handled while this cycle ran
    since = f", waiting since {_when(min(times))}" if times else ""
    if len(names) == 1:
        return f"{names[0]} in {box}/{since}"
    return f"{len(names)} reports in {box}/{since}, the newest {newest or names[-1]}"


def anomaly_waits(root, cfg, anomaly):
    """What an anomaly that reaches a person says of itself: its kind, and what waits (WAITING-ONE-ALARM).

    A request or report the implementer wrote is named with since when; any other anomaly
    says its first fact, which names what it measured.
    """
    kind = anomaly.get("kind")
    names = [str(name) for name in anomaly.get("reports") or []]
    if names and kind in ("decision-requested", "report-waiting"):
        return f"{kind}: {waiting_reports(root, cfg, names)}"
    facts = anomaly.get("facts")
    return f"{kind}: {facts[0]}" if isinstance(facts, list) and facts else str(kind)


def anomaly_reports(anomalies, names):
    """The reports among `names` a standing anomaly stands for: those it groups, and its own (WAITING-ONE-ALARM).

    The watchdog's report of an anomaly is known by the kind its name carries, whatever
    follows it: one written under an older name is a report of the same kind of condition,
    and the alarm for that kind stands for it as well. The implementer's reports are known
    by name, from the anomaly that groups them.
    """
    kinds = {str(anomaly.get("kind")) for anomaly in anomalies}
    grouped = {name for anomaly in anomalies for name in anomaly.get("reports") or []}
    out = set()
    for name in names:
        own = re.search(r"-ANOMALY-(.+)\.md$", name) if A.from_watchdog(name) else None
        if name in grouped or (own and any(own.group(1) == kind or own.group(1).startswith(kind + "-")
                                           for kind in kinds)):
            out.add(name)
    return out


def queue_past_a_question(root):
    """(what waits, the READY item to take) when a question waits and READY work stands (#84).

    The architect is a person's quota and attention, and both run out. An open
    decision cannot be answered by a nudged turn (#20), but it must not stop the
    queue either: the slice it blocks is parked and the next READY item is taken.
    None when nothing waits, or when nothing is READY and waiting is all there is.
    """
    ready = A.ready(root)
    if not ready:
        return None
    asked = [d for d in A.decisions(root, "open") if d.get("asked_at")]
    if asked:
        return min(asked, key=lambda d: d["asked_at"])["id"], ready[0]["id"]
    blocked = A.board(root)["blocked"]
    return (blocked[0]["id"], ready[0]["id"]) if blocked else None


def parked_note(cfg, waits, ready_id):
    """What a nudge adds when a question waits and READY work stands (#84), in the project's language."""
    return language.text(cfg, "prompt.nudge-parked", waits=waits, ready=ready_id)


def secondary_note(cfg, found):
    """What a nudge adds when nothing is READY here and a secondary project has work (#8), in the project's language."""
    return language.text(cfg, "prompt.nudge-secondary", name=found["name"], root=found["root"], item=found["item"])


def record_turn_flags(root, role, flags, reason):
    """A turn whose added flags cannot be recorded starts nothing (TRIAGE-3-LOW)."""
    if not flags:
        return True
    try:
        A.record_actor_flags(root, role, flags, reason)
    except Exception as exc:
        refused = (f"could not record the flags added to the {role}: {A.redact(str(exc))}; "
                   "no turn started; restore access to .polyctl/ledger/actor-flags.jsonl and retry")
        print(refused)
        tell_turn_refused(root, role, refused)
        return False
    return True


def record_pinned(root, pinned):
    """Record a wake's added flags before allowing its launch (TRIAGE-3-LOW)."""
    return record_turn_flags(root, "architect", pinned,
                             "the architect's command names no permission mode, so polyctl appends the one its adapter pins")


def _schedule_hunt(root, cfg, st):
    """Start one bounded, detached bug hunt when it is switched on and due: a schedule, never a loop (#45).

    Nor while harness configuration nobody has seen stands in the tree, as no turn polyctl starts here runs then
    (HARNESS-CONFIG); a hunt held is due again next cycle.
    """
    from . import features as F
    if not F.enabled(cfg, "hunter") or not S.get(cfg, "hunter.argv") or A.hold_state(root):
        return False
    if time.time() - float(st.get("last_hunt") or 0) < S.get(cfg, "hunter.every_hours") * 3600:
        return False
    unseen = harness_config_hold(root)
    if unseen:
        print(f"{unseen}; not starting a bug hunt")
        return False
    log = os.path.join(STATE_DIR, A.project_file_name("hunt-log", A.project_key(root)))
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(log, "a", encoding=UTF8) as fh:
        fh.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} hunt ===\n")
        fh.flush()
        subprocess.Popen([sys.executable, "-m", "polyctl", "-C", root, "hunt", "run"], cwd=A.self_child_cwd(),
                         stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True,
                         env=A.self_child_env(dict(os.environ, POLYCTL_ROLE="hunter")))
    st["last_hunt"] = time.time()
    save_state(root, st)
    print("started a bounded bug hunt")
    return True


# Records the exit of `polyctl catchup` and exits with it, so the next cycle can read the status after this
# process is gone. The catch-up command is every argument after the status path: no author family, no --by.
_CATCHUP_RECORD = (
    "import os,subprocess,sys\n"
    "s=sys.argv[1];c=sys.argv[2:];n=subprocess.call(c)\n"
    "f=os.open(s,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o644)\n"
    "os.write(f,b'%d\\n'%n);os.fsync(f);os.close(f);raise SystemExit(n)\n"
)


def _catchup_log_path(root):
    return os.path.join(STATE_DIR, A.project_file_name("catchup-log", A.project_key(root)))


def _catchup_status_path(root):
    return os.path.join(STATE_DIR, A.project_file_name("catchup-status", A.project_key(root)))


def _pid_exists(pid):
    """Whether `pid` exists. Signal 0 asks and does not stop the process.

    On Windows signal 0 is CTRL_C_EVENT, so the portable probe asks instead (#71).
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        return bool(A._pid_alive(pid))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _process_zombie(pid):
    if os.name == "nt":
        return False
    try:
        from . import procs
        return bool(procs.zombie(pid))
    except Exception:
        return False


def _process_command(pid):
    """The command `ps -p PID -o command=` prints, or "" when it cannot be read.

    The same `ps` the process table falls back to (procs.py). A reused pid whose command is not the
    catch-up this schedule started must not count as that catch-up.
    """
    from . import procs
    if os.name == "nt":
        argv = procs.argv(pid) or []
        return " ".join(str(part) for part in argv)
    text = procs._run(["ps", "-p", str(int(pid)), "-o", "command="])
    return " ".join(str(text or "").split())


def _command_is_scheduled_catchup(command, root):
    return bool(command) and f"-C {root} catchup --limit" in command


def _catchup_process_live(pid, root):
    """Whether `pid` is still the catch-up this schedule started, and not a reused number."""
    if not _pid_exists(pid) or _process_zombie(pid):
        return False
    return _command_is_scheduled_catchup(_process_command(pid), root)


def _read_exit_file(path):
    try:
        text = open(path, encoding=UTF8).read().strip()
    except OSError:
        return None
    if text.isdigit():
        return int(text)
    return None


def _wait_exit(pid):
    """The exit status of a child this process can still reap, or None."""
    if os.name == "nt":
        return None
    try:
        waited, status = os.waitpid(int(pid), os.WNOHANG)
    except (ChildProcessError, OSError, ValueError):
        return None
    if waited == 0 or not os.WIFEXITED(status):
        return None
    return os.WEXITSTATUS(status)


def _catchup_log_reason(root):
    """The last line of the catch-up log: what a failed run said, for the alarm."""
    try:
        with open(_catchup_log_path(root), encoding=UTF8, errors="replace") as fh:
            lines = [line.strip() for line in fh if line.strip()]
    except OSError:
        return ""
    return lines[-1] if lines else ""


def _catchup_observe_exit(root, st, pid):
    """When the scheduled pid is gone, exit 1 raises one alarm. Exit 3 does not start another at once.

    `last_catchup` was written when the child started, so the interval holds either exit. The alarm's
    window holds a second raise for six hours when this pid is seen again.
    """
    if st.get("catchup_settled") == pid:
        return
    other_live = _pid_exists(pid) and not _process_zombie(pid)
    code = _read_exit_file(_catchup_status_path(root))
    if code is None and not other_live:
        code = _wait_exit(pid)
    elif not other_live:
        _wait_exit(pid)
    if code == 1:
        reason = _catchup_log_reason(root)
        notify(f"{A.project_key(root)}: catch-up failed",
               reason or "a scheduled catch-up exited 1",
               root, key="catchup-failed", window=6 * 3600, audience="human")
    if _DRY_RUN.get():
        return
    st["catchup_settled"] = pid
    st.pop("catchup_pid", None)
    save_state(root, st)
    try:
        os.remove(_catchup_status_path(root))
    except OSError:
        pass


def _catchup_child_running(root, st):
    """Whether a catch-up this schedule started is still that process. A finished one is noted."""
    pid = st.get("catchup_pid")
    if not pid:
        return False
    if _catchup_process_live(pid, root):
        return True
    _catchup_observe_exit(root, st, pid)
    return False


def _start_catchup(root, cfg, st):
    limit = S.get(cfg, "catchup.limit")
    log = _catchup_log_path(root)
    status = _catchup_status_path(root)
    os.makedirs(STATE_DIR, exist_ok=True)
    try:
        os.remove(status)
    except OSError:
        pass
    try:
        with open(log, "a", encoding=UTF8) as fh:
            fh.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} catchup ===\n")
            fh.flush()
            # The recorder writes this catch-up's exit where the next cycle can read it, then runs
            # `polyctl -C <root> catchup --limit N`. Nothing a person states is passed: no --author-family, no --by.
            proc = subprocess.Popen(
                [sys.executable, "-c", _CATCHUP_RECORD, status, sys.executable, "-m", "polyctl", "-C", root,
                 "catchup", "--limit", str(limit)],
                cwd=A.self_child_cwd(), stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
                start_new_session=True, env=A.self_child_env())
    except OSError as exc:
        print(f"could not start a catch-up: {exc}")
        return False
    st["last_catchup"] = time.time()
    st["catchup_pid"] = proc.pid
    st.pop("catchup_settled", None)
    save_state(root, st)
    print("started a bounded catch-up")
    return True


def _schedule_catchup(root, cfg, st):
    """Start one bounded, detached catch-up when it is switched on and due: a schedule, never a loop.

    `catchup.every_hours` 0 starts nothing and does not read waivers. The child is
    `polyctl -C <root> catchup --limit <catchup.limit>` and nothing a person states (`--author-family`,
    `--by`): a waived range stays reviewed by a family other than its author's. The run spends the
    reviewer's quota. Nor while the tree is held, or while harness configuration nobody has seen stands
    in it, as no turn polyctl starts here runs then. A dry cycle says it would start one and starts nothing.
    """
    if S.get(cfg, "catchup.every_hours") <= 0:
        return False
    try:
        waivers = A.open_waivers(root)
    except Exception as exc:
        print(f"open waivers cannot be read ({type(exc).__name__}); not starting a catch-up")
        return False
    if not waivers or A.hold_state(root):
        return False
    unseen = harness_config_hold(root)
    if unseen:
        print(f"{unseen}; not starting a catch-up")
        return False
    if _catchup_child_running(root, st):
        return False
    if time.time() - float(st.get("last_catchup") or 0) < S.get(cfg, "catchup.every_hours") * 3600:
        return False
    if _DRY_RUN.get():
        print("would start a catch-up")
        return False
    return _start_catchup(root, cfg, st)


def harness_config_hold(root):
    """Why no turn may start in this tree now, or None: what a harness reads from it changed and no person has seen it,
    or it cannot be read (HARNESS-CONFIG).

    A hook the implementer writes into .claude/settings.json runs in the next session started here - its own nudge, the
    architect's wake or refill, a hunt - before any review has seen it. Each asks right before it starts, as each reads
    the hold, since an agent can write one after the cycle began; one that cannot be read holds them all.
    """
    try:
        unseen = A.unseen_harness_config(root)
    except Exception as exc:
        return f"what a harness reads from this tree cannot be read ({' '.join(str(exc).split())[:160]})"
    if not unseen:
        return None
    return (f"harness configuration nobody has seen stands in this tree: {A.harness_config_line(unseen, limit=10)} - "
            "a person reads it with polyctl harness seen --by <name>")


def turn_hold(root, cfg, role):
    """Why a turn of `role` may not start with the command composed from `cfg`, or None: its block says otherwise of it
    than the command last accepted, judged by the configuration the command came from (TURN-ARGV).

    harness_config_hold reads .polyctl/config.json again, and an agent can put it back between the two readings; what
    starts is what this cycle composed.
    """
    try:
        unseen = A.unseen_turn(root, cfg, role)
    except Exception as exc:
        return f"the {role}'s command cannot be compared with the one accepted ({' '.join(str(exc).split())[:160]})"
    if not unseen:
        return None
    return (f"harness configuration nobody has seen stands in this tree: {A.harness_config_line([unseen])} - a person "
            "reads it with polyctl harness seen --by <name>")


def tell_turn_refused(root, role, refused):
    """Name a turn the watchdog refuses to a person, once for what refuses it (TURN-ARGV): its configuration must
    change, and nothing an agent does or a person records lets it start as it stands."""
    notify(f"{A.project_key(root)}: {'nudge' if role == 'implementer' else 'architect wake'} refused", refused, root,
           key=f"turn-refused:{role}", window=6 * 3600, audience="human", what=refused)


def tell_harness_config(root, project):
    """Name to a person, each cycle, every change to what a harness reads here that nobody has seen (HARNESS-CONFIG).

    One alarm for what the changes hold: it rings once for them and climbs the ladder while they stand, and rings again
    when they change. Seen, or gone from the tree, it is no longer raised and its episode closes.
    """
    try:
        unseen = A.unseen_harness_config(root)
    except Exception as exc:
        _FACTS["harness_config"] = "unreadable"
        notify(f"{project}: harness configuration cannot be read",
               f"what a harness reads from this tree cannot be read ({' '.join(str(exc).split())[:160]}), so no wake, "
               "refill, nudge or hunt starts here until it can", root, key="harness-config", window=6 * 3600,
               audience="human", what="unreadable")
        return
    _FACTS["harness_config"] = len(unseen)
    if unseen:
        notify(f"{project}: harness configuration nobody has seen",
               f"{A.harness_config_line(unseen, limit=20)}: what a harness reads from this tree changed, and no wake, "
               "refill, nudge or hunt starts here until a person reads it - polyctl harness seen --by <name>",
               root, key="harness-config", window=6 * 3600, audience="human", what=A.harness_config_digest(unseen))


def open_work(cfg, root):
    """Is there something for the implementer to continue? Cheap signals only.

    Only signals that mean *work*. Mail counts when it is addressed to the
    implementer — its own outgoing reports and the watchdog's anomaly files once
    counted as "unread mail", so every report the implementer wrote was a reason
    to nudge it into writing another. Dirty paths count outside the coordination
    directories; a review counts only if it is newer than HEAD.
    """
    reasons = []
    if A.implementer_inbox(root, cfg):
        reasons.append("unread mail")
    # A slice the board says is running is work, whether or not a file has
    # changed yet: an implementer that has just started one and ended its turn
    # on a plan must be nudged back into it.
    if A.board(root)["running"]:
        reasons.append("slice running")
    rs = A.reviewer_state(root)
    # A reviewer that was unavailable with no known window - an expired login, a
    # missing binary - is not work a nudge can do; nudging for it never ended (audit).
    if rs.get("pending_review") and rs.get("until") and rs["until"] <= time.time():
        reasons.append("reviewer window reopened — re-run the pending review")
    if A.product_dirty(root, cfg):
        reasons.append("uncommitted changes")
    # Findings are the newest review that produced a verdict; an UNAVAILABLE or
    # INVALID file is not a finding anyone can act on (audit).
    from .storage import LedgerCorruption, read_chained_jsonl
    try:
        rows = read_chained_jsonl(A.review_ledger_path(root), A.REVIEW_CHAIN)
    except (OSError, ValueError, LedgerCorruption):
        rows = []
    latest = next((row for row in reversed(rows) if isinstance(row, dict)
                   and row.get("verdict") in ("APPROVED", "NEEDS_CHANGES")), None)
    if latest and latest["verdict"] == "NEEDS_CHANGES":
        try:
            head_at = int(A._git_text(root, "log", "-1", "--format=%ct") or 0)
            rev_at = int(latest.get("at") or 0)
        except (OSError, ValueError):
            rev_at, head_at = 1, 0
        if rev_at > head_at:
            reasons.append("open review findings")
    return reasons


WAKE_SIGNATURES = (
    ("quota", r"(hit your (?:session|usage|weekly|monthly) limit[^\n]*|usage limit[^\n]*|"
              r"rate limit(?:ed)?[^\n]*resets?[^\n]*|out of (?:credits|quota)[^\n]*)"),
    ("binary", r"(does not support this model[^\n]*|version [^\n]*required[^\n]*|"
               r"command not found[^\n]*|No such file or directory[^\n]*|env: node: [^\n]*)"),
    ("session", r"(No conversation found[^\n]*|[Ss]ession[^\n]{0,40}not found[^\n]*|"
                r"Invalid session[^\n]*)"),
    ("other", r"(API Error: \d{3}[^\n]*|Error: [^\n]{8,})"),
)


# The architect's usage limit comes back within five hours of being hit; a reset
# a message names further away than that cannot be the one it meant (#40). That is
# the short window: a limit that names its period is as long as that period.
ARCHITECT_QUOTA_WINDOW = S.default("architect.quota_window_hours") * 3600

# The periods a usage-limit message may name, and their lengths (ARCHITECT-WAKE-QUOTA).
LIMIT_PERIODS = {"weekly": 7 * 86400, "monthly": 31 * 86400}


def limit_window(text):
    """How long the limit a usage-limit message names lasts: its period when it names one, else the short window.

    The length bounds how far ahead a clock-only reset may roll (parse_reset). A weekly
    limit that named only a clock time already past when it was written was read against
    the five-hour window, as the time that had gone, so its block ended at once and the
    next cycle could wake the architect again, days before its week was over
    (ARCHITECT-WAKE-QUOTA).
    """
    named = re.search(r"\b(weekly|monthly)\b", str(text or ""), re.I)
    return LIMIT_PERIODS[named.group(1).lower()] if named else S.get(None, "architect.quota_window_hours") * 3600


RESET_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def _reset_clock(hour, minute, meridiem):
    """(hour, minute) on a 24-hour clock from "9", "20", "pm"."""
    h, mi, ap = int(hour), int(minute or 0), (meridiem or "").lower()
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    return h, mi


def parse_reset(text, now=None, window=None):
    """When does the quota come back? "resets 4:30am" / "resets in 4h 43m" / "resets Sep 14 at 4am" / None.

    `now` is when the message was written, not when it is read: a log line read
    again hours later keeps the reset it named. A clock time already past rolls to
    the next day only while that stays inside `window`, the limit's own length;
    otherwise the message meant the time that has gone. On 2026-09-07 a 17:48
    "resets 9:20pm" was re-read after 21:20 on every cycle and pushed a day ahead
    each time, so the block it raised never ended (#40).

    A relative reset may count days as well: keyflip states a weekly window's as
    "resets in 3d 4h", and read without them it said nothing (ARCHITECT-WAKE-QUOTA).
    """
    now = now or time.time()
    m = re.search(r"resets?\s+in\s+((?:\d+\s*[dhms]\s*)+)", text, re.I)
    if m:
        secs = 0
        for n, u in re.findall(r"(\d+)\s*([dhms])", m.group(1), re.I):
            secs += int(n) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[u.lower()]
        return now + secs
    # A weekly limit names its day: "resets Sep 14 at 4am". It was read as no reset
    # at all, so a week-long block was retried every few hours (#41).
    m = re.search(r"resets?\s+(?:on\s+)?(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+"
                  r"(\d{1,2})(?:,?\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?)?", text, re.I)
    if m:
        month = RESET_MONTHS.index(m.group(1).lower()) + 1
        h, mi = _reset_clock(m.group(3) or "0", m.group(4), m.group(5))
        lt = time.localtime(now)
        cand = time.mktime((lt.tm_year, month, int(m.group(2)), h, mi, 0, 0, 0, -1))
        if cand < now - 180 * 86400:          # December's message read in January
            cand = time.mktime((lt.tm_year + 1, month, int(m.group(2)), h, mi, 0, 0, 0, -1))
        return cand
    m = re.search(r"resets?\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", text, re.I)
    if not m:
        return None
    h, mi = _reset_clock(m.group(1), m.group(2), m.group(3))
    lt = time.localtime(now)
    cand = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, mi, 0, 0, 0, -1))
    if cand <= now and (window is None or cand + 24 * 3600 - now <= window):
        cand += 24 * 3600
    return cand


def wake_error(log_path):
    """What the last architect wake said, if it failed.

    {"text", "binary", "when", "kind", "resets_at"} or None. The wake is
    detached, so its outcome can only be read on the next cycle from the log
    segment it wrote. Forty identical failures went unread because nothing
    looked. `kind` is what the caller should do about it: a stale *binary* wants
    another binary, a *quota* wants a wait until `resets_at`, a dead *session*
    wants rediscovery.
    """
    try:
        tail = open(log_path, errors="replace", encoding=UTF8).read()[-20000:]
    except OSError:
        return None
    segs = re.split(r"^=== (\S+ \S+) (escalate|refill)(?: (.*?))? ===$", tail, flags=re.M)
    if len(segs) < 5:
        return None
    when, _, binary, body = segs[-4], segs[-3], segs[-2] or "", segs[-1]
    try:
        at = time.mktime(time.strptime(when, "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        at = None
    for kind, pat in WAKE_SIGNATURES:
        m = re.search(pat, body)
        if m:
            text = m.group(1).strip()[:300]
            # A reset is read against when the wake wrote it, not against this cycle, and
            # within the limit the stop names: its period, or the short window.
            resets_at = parse_reset(body, now=at, window=limit_window(text)) if kind == "quota" else None
            streak = 0
            if kind == "quota" and resets_at is None:
                # How many wakes in a row stopped on a weekly or monthly limit that named no reset, this
                # one the last (ARCHITECT-WAKE-QUOTA-2): each waits twice as long as the one before.
                for index in range(len(segs) - 4, 0, -4):
                    if not _period_without_reset(segs[index], segs[index + 3]):
                        break
                    streak += 1
            return {"text": text, "binary": binary, "when": when, "at": at, "kind": kind,
                    "resets_at": resets_at, "streak": streak}
    return None


def _period_without_reset(when, body):
    """Whether a wake's segment stopped on a weekly or monthly limit whose words name no reset."""
    m = re.search(dict(WAKE_SIGNATURES)["quota"], body)
    if not m:
        return False
    try:
        at = time.mktime(time.strptime(when, "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return False
    text = m.group(1).strip()[:300]
    return limit_window(text) > S.get(None, "architect.quota_window_hours") * 3600 \
        and parse_reset(body, now=at, window=limit_window(text)) is None


def wake_failed(failure, since):
    """Whether the wake started at `since` failed, from what `wake_error` read of the log (#69).

    A failure written before that wake belongs to an earlier one, and a model's own prose
    saying "Error:" is not a failure.
    """
    return bool(failure) and (failure.get("at") or 0) >= int(since or 0) - 2 \
        and (failure.get("kind") != "other" or "API Error" in failure.get("text", ""))


def wake_failure_told(failure):
    """What a failed wake says, for the ladder: its kind, its binary and its words (NOISE-REPEATS).

    Not the time it was read at, and not an id that changes on every attempt, such as the
    request id a provider puts in its error: each retry after a 529 read as another failure.
    Another kind, another binary or other words is something new, and is told.
    """
    failure = failure or {}
    # A request id is masked by its key first: one of letters alone has no digit for the rule after it to find,
    # and each retry read as news (NOISE-REPEATS-2).
    text = re.sub(r'(?i)(request[ _-]?id"?\s*[:=]\s*"?)[^"\s,}]+', "\\1…", A.redact(str(failure.get("text") or "")))
    words = re.sub(r"(?<![\w-])(?=[\w-]*\d)[\w-]{8,}", "…", text)
    return f"{failure.get('kind')}:{failure.get('binary') or '?'}:{' '.join(words.split())}"


def tell_retried_wake(root, cfg, st, dry_run=False):
    """Tell the phone of a wake retried after a failed one, once it is known not to have failed (NOISE-REPEATS).

    The line went out as the wake started, before anything said how it went, and a wake is
    retried every fifteen minutes while a transport error lasts: rebuilt in a temporary
    project, a day of 529s sent the phone 95 "architect woken" lines about an architect
    nobody woke, beside the alarm that said the wake was failing. A retry is told when its own
    log segment shows no failure and it has ended, or has run for the fifteen minutes the
    watchdog leaves between wakes; one that failed was no woken architect, and its failure is
    already on the ladder. Returns whether it was told.
    """
    retry = st.get("wake_retry")
    if not isinstance(retry, dict):
        return False
    try:
        running = time.time() - float(retry.get("at") or 0) < 900 and arch_alive(root, cfg.get("architect") or {})
    except TableUnreadable:
        running = True                    # it may run: it is told once that can be seen (WINDOWS-TABLE-CLOSED)
    if running:
        return False                      # still running, and a failing one can take minutes to say so
    failure = wake_error(os.path.join(STATE_DIR, A.project_file_name("escalate-log", A.project_key(root))))
    worked = not wake_failed(failure, retry.get("at") or 0)
    if dry_run:
        if worked:
            print("DRY RUN: would tell the phone the architect was woken after failed attempts")
        return False
    st.pop("wake_retry", None)
    save_state(root, st)
    if worked:
        _tell_phone(root, language.text(cfg, "watchdog.architect-woken-retried", n=retry.get("reports"),
                                        pid=retry.get("pid")))
    return worked


def quota_block_until(err, now=None, stated=None):
    """Until when a quota error read from the wake log blocks a wake; None once it no longer does.

    The block ends at the reset the message named or, when it named none, one
    limit window after the message was written. An older error describes a
    window that is over, however many times the log is read again (#40).

    `stated` is the reset the provider's own reading states for a spent window
    (architect_quota_until). It only moves the end later: a wake started before it
    stops on that window again, and without it the end is what it always was
    (ARCHITECT-WAKE-QUOTA).
    """
    now = now or time.time()
    if not err or err.get("kind") != "quota":
        return None
    window = S.get(None, "architect.quota_window_hours") * 3600
    span = window
    if not err.get("resets_at") and err.get("streak"):
        # A weekly or monthly limit that named no reset held its wakes one short window each, so the
        # architect was woken again and again before its period was over. Each wake in a row that stops
        # on one waits twice as long as the last, and never longer than the period (ARCHITECT-WAKE-QUOTA-2).
        span = min(window * 2 ** (int(err["streak"]) - 1), limit_window(err.get("text")))
    until = max(err.get("resets_at") or ((err.get("at") or now) + span), stated or 0)
    return until if until > now else None


def architect_quota_until(err, argv, now=None):
    """Until when a usage-limit stop read from an architect wake's log holds its wakes; None once it does not.

    The implementer's quota handling reads the machine's reading of the providers'
    windows: keyflip's lines, taken by the quota command the adapters declare and kept in
    ~/.polyctl/quota.json, which the quota gate stops a turn on at `quota.block_percent` and an
    account rotation reads for the provider an adapter's `quota` block names
    (A.provider_window). The wake reads the same reading, for the provider `argv` spends.
    When that window is spent, at the gate's percent, the reset it states is one the wake
    is not started before. A window with headroom stopped nothing, so its reset says
    nothing of this stop. With no such reading the block is quota_block_until's alone, as
    it always was (ARCHITECT-WAKE-QUOTA).
    """
    if not err or err.get("kind") != "quota":
        return None
    provider = A.provider_of(argv)
    window = A.provider_window(provider) if provider else None
    spent = bool(window) and (window.get("pct") or 0) >= S.get(None, "quota.block_percent")
    return quota_block_until(err, now=now, stated=parse_reset(window.get("raw") or "", now=now) if spent else None)


def quota_ok(adapter):
    """Is there headroom to spend a turn?

    Prefer an explicit budget over a guessed threshold. keyflip enforces
    per-account 5h/7d budgets when the user has set them, and a policy someone
    chose beats a number this script invented — so ask it first and only fall
    back to reading the raw window when no budget exists. A breached budget stops
    the turn, whatever the window says; a budget not breached is headroom. Which
    account's breach counts is quota_budget's to say.

    `adapter` is the package's, A.metered_adapter's: reading the window runs the command it declares, and a
    layer the implementer writes chose one that ran (TRIAGE-HIGHS).
    """
    budget = A.quota_budget(adapter)
    if budget["breached"]:
        return False
    if budget["accounts"]:
        return True
    ceiling = S.get(None, "quota.block_percent")
    for line in A.quota(adapter):
        for token in line.replace("%", "% ").split():
            if token.endswith("%"):
                try:
                    if float(token[:-1]) >= ceiling:
                        return False
                except ValueError:
                    pass
    return True


# ---- a slice parked on the implementer's usage limit (QUOTA-PARK) -----------------------------
#
# A usage limit was read only where an architect's wake had failed on one. An implementer that
# stopped on its own limit mid-slice read as an agent ignoring its nudges: each nudge died on the
# same limit until the backoff ran out and a person was told it was stuck. Its slice is parked
# instead, and the reset resumes it.

# The `needs:` of a slice parked on quota, and the word the watchdog knows its parks by.
QUOTA_NEEDS = "quota"
# The note a parked item keeps its own `needs:` in, on the board itself, so a park the watchdog's state lost
# gives it back as one that stood does (QUOTA-PARK-2).
QUOTA_HELD = "held-needs"
# A failed nudge's tail is the log's last lines: what stands before its own header is an earlier turn's.
NUDGE_HEADER = re.compile(r"=== \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} nudge.*?===")
# While a park holds, keyflip is asked to rotate a spent window at most this often, as wakes are spaced:
# a rotation is machine-wide, and one asked every cycle while no account has headroom would move every
# session on the provider every few minutes.
QUOTA_ROTATION_SPACING = 900


def usage_limit_stop(cfg, st, adapter=None, last=None):
    """Did the implementer stop on its usage limit? {"at", "text", "resets_at", "hours", "source"} or None (QUOTA-PARK).

    Two readings can say so, and the newer of them decides: the transcript, where its newest words
    are a reply the harness wrote in the model's place (`last_message`, or `last` when the caller
    has read it), and the nudge that died within seconds of starting (`last_error`), whose tail is
    its own process's output. Each is searched for the words the implementer's adapter declares
    its harness stops on (`quota_stops`), in the order it declares them. An adapter that declares
    none is never read as stopped: one harness's words are no other's, and while the stop was read
    by one pattern in one harness's wording, another harness's limit never parked anything. The
    model's own words are never read either: an implementer at work on quota handling writes about
    usage limits, and a reply of its own that names one is no stop.

    The reset is the one the harness's reply records beside its words (`quota_reset_path`), else
    the one its words name - in epoch seconds, where the stop's words hold an `epoch`, or as
    `parse_reset` reads them against when they were written - and it counts only after the stop
    and within the limit's own `hours`: a clock time is the next one inside them, and a reset
    further away is none the words can mean. Read within five hours, a weekly limit that named
    4am at 18:17 read as that morning's, already gone, and its slice was parked with no reset.
    """
    adapter = A.implementer_adapter(cfg) if adapter is None else adapter
    stops = A.quota_stops(adapter)
    if not stops:
        return None
    said = []
    last = A.last_message(cfg) if last is None else last
    if last and last.get("at"):
        said.append((last["at"], last["text"] if last["in_place"] else "", "transcript", last.get("record")))
    failed = st.get("last_error") if isinstance(st.get("last_error"), dict) else {}
    if failed.get("tail") and isinstance(failed.get("at"), (int, float)):
        said.append((float(failed["at"]), NUDGE_HEADER.split(str(failed["tail"]))[-1], "nudge", None))
    if not said:
        return None
    at, text, source, record = max(said, key=lambda reading: reading[0])
    for stop in stops:
        found = stop["words"].search(text)
        if not found:
            continue
        path, window = A.quota_reset_path(adapter), stop["hours"] * 3600
        recorded = A._path_value(record, path) if record and path else None
        epoch = found.groupdict().get("epoch")
        read = [recorded if isinstance(recorded, (int, float)) and not isinstance(recorded, bool) else None,
                float(epoch) if epoch else None, parse_reset(text, now=at, window=window)]
        return {"at": at, "text": A.redact(found.group(0).strip())[:300], "source": source, "hours": stop["hours"],
                "resets_at": next((reset for reset in read if reset is not None and at < reset <= at + window), None)}
    return None


def quota_park_for(stop, items, now, retry):
    """The park a stop makes of `items`: until its reset or, where its words named none, until one nudge tries again.

    The retry is `retry` seconds after the stop, or the limit's own hours where those are fewer: a
    limit gone within them is gone by then.
    """
    named = stop["resets_at"] is not None
    hours = stop.get("hours")
    until = stop["resets_at"] if named else stop["at"] + min(retry, hours * 3600 if hours else retry)
    return {"items": list(items), "at": stop["at"], "text": stop["text"], "until": until, "named": named,
            "source": stop["source"], "since": now}


def quota_park_step(stop, park, resumed, running, parked, now=None, spoken=None, retry=None):
    """What a usage-limit stop asks of this cycle: (action, park). It reads and writes nothing (QUOTA-PARK).

    `stop` is what `usage_limit_stop` read this cycle, `park` the park that stands, `resumed` the
    time of the stop the last park ended for, `running` the implementer's ids under the board's
    `running`, `parked` the ids blocked on quota, and `spoken` when a person or the model last
    spoke in the transcript (`last_message`). A stop whose words named no reset is tried again
    `retry` seconds after it (`watchdog.quota_retry_hours`). The action is None, "park", "hold",
    "resume" or "clear":

    - a stop parks the running items, unless a park has already ended for it: a stop is parked,
      and resumed after, once. A stop whose reset has already passed resumes at once;
    - a park holds until its reset, or until its retry where it named none, and a newer stop
      gives it that stop's. A park with no end held for as long as its stop stood, and while no
      turn runs nothing moves a stop on;
    - it resumes then, or as soon as the transcript went on past its stop - a person resumed the
      session, the model answered - since that is the limit gone, whatever time it named. A stop
      that still stands when it is tried again is a newer stop, and parks again: one nudge a
      retry, never a loop;
    - a park whose items someone took off `blocked` is over, and nothing is moved back;
    - items blocked on quota with no park standing are a park the watchdog's state lost, torn or
      deleted: a stop read now parks them again, and without one nothing says the limit stands,
      so they resume.
    """
    now = time.time() if now is None else now
    retry = S.get(None, "watchdog.quota_retry_hours") * 3600 if retry is None else retry
    fresh = stop is not None and stop["at"] > (resumed or 0)
    if park is None:
        if parked and not fresh:
            return "resume", {"items": list(parked), "at": resumed or 0, "until": now, "named": False, "lost": True}
        if not fresh or not (running or parked):
            return None, None
        park = quota_park_for(stop, list(parked) + [item for item in running if item not in parked], now, retry)
        return ("resume" if park["until"] <= now else "park"), park
    if not set(park.get("items") or ()) & set(parked):
        return "clear", park
    if stop is not None and stop["at"] > (park.get("at") or 0):
        newer = quota_park_for(stop, park.get("items") or (), now, retry)
        park = dict(park, **{key: newer[key] for key in ("at", "text", "until", "named", "source")})
    elif spoken and spoken > (park.get("at") or 0):
        return "resume", dict(park, went_on=True)
    return ("resume" if (park.get("until") or 0) <= now else "hold"), park


def quota_needs(park):
    """The `needs:` a slice parked on quota carries: its reset, or when one nudge tries again where none was named."""
    return f"{QUOTA_NEEDS} ({'resets' if park.get('named') else 'retry'} {_when(park.get('until'))})"


def parked_on_quota(item):
    """Is a board item blocked on quota, as a park writes it: `needs: quota`, with or without its time?"""
    return (item["notes"].get("needs") or "").split(" (")[0].strip() == QUOTA_NEEDS


def implementers_item(item, cfg):
    """Is a board item the implementer's: tagged for no actor, or for the implementer by its role or its name?

    `role:` tags an item for a particular actor, and an item another actor holds does not stop when
    the implementer does.
    """
    role = (item["notes"].get("role") or "").strip()
    return not role or A.role_of(role, cfg) == "implementer"


def quota_park(root, cfg, st, dry_run=False, now=None, adapter=None):
    """Keep the running slice parked while the implementer's usage limit stands; True when the cycle stands down.

    What `quota_park_step` decides, written. A park moves the implementer's running items to
    `blocked` with `needs: quota (resets <time>)`, or `needs: quota (retry <time>)` where no reset
    was named, and tells a person; while it holds, no nudge is sent. When it ends the items go back
    to `running`, with any `needs:` the implementer had written on them, and the cycle goes on to
    the nudge, which resumes the implementer's session through its adapter's resume command: the
    session the stop was read from. A park that ends forgets the backoff the limit ran up, since
    the nudges that died on it were no agent ignoring them.

    With `keyflip.rotation` on, a park that would be made asks keyflip to rotate a spent window,
    as the nudge it stands in front of would, and one that holds asks again every fifteen minutes:
    an account with headroom ends it at once. A board line that already says what the park says is
    left as it is. Dry, it neither rotates nor writes (QUOTA-PARK).

    It decides on one reading of the board and moves on that same reading. Each move read the board
    again, so a row a hand moved while the park was decided - to done, say, while keyflip was asked -
    was moved on from wherever it had gone. A board that changed meanwhile moves nothing: the cycle
    stands down, and the next decides again on the board as it stands (SLICE-LIFECYCLE-2).
    """
    now = time.time() if now is None else now
    adapter = A.implementer_adapter(cfg) if adapter is None else adapter
    edit = A.BoardEdit(root)
    board = edit.board
    parked = [item["id"] for item in board["blocked"] if parked_on_quota(item)]
    said = {item["id"]: item["notes"].get("needs") for item in board["blocked"]}
    standing = st.get("quota_park") if isinstance(st.get("quota_park"), dict) else None
    if standing is None and not parked and not A.quota_stops(adapter):
        return False                      # nothing parked, and nothing this harness says is a stop
    last = A.last_message(cfg)
    action, park = quota_park_step(usage_limit_stop(cfg, st, adapter, last=last), standing, st.get("quota_resumed"),
                                   [item["id"] for item in board["running"] if implementers_item(item, cfg)],
                                   parked, now, spoken=(last or {}).get("spoken"),
                                   retry=S.get(cfg, "watchdog.quota_retry_hours") * 3600)
    if action is None:
        return False
    if action == "park" or (action == "hold" and now - float(st.get("quota_rotation_asked") or 0)
                            >= QUOTA_ROTATION_SPACING):
        if not dry_run:
            st["quota_rotation_asked"] = now
            headroom = A.rotate_if_exhausted(cfg, (adapter.get("resume") or {}).get("argv") or [], "implementer")
            if headroom["ok"] and headroom["rotated"]:
                action, park = "resume", dict(park, rotated=headroom["text"])
            elif action == "hold" and park == standing:
                save_state(root, st)      # when it was asked, so the next cycle does not ask again
    items = ", ".join(park.get("items") or ())
    if action in ("clear", "resume"):
        back = [item for item in park.get("items") or () if item in parked] if action == "resume" else []
        if action == "resume" and dry_run:
            print(f"DRY RUN: would end the park of {items} on quota and go on to resume the implementer's session")
            return True
        if not dry_run:
            # The `needs:` each item had before the park: the park's own record, or the board's where the
            # watchdog's state lost the park (QUOTA-PARK-2).
            held = {item["id"]: item["notes"].get(QUOTA_HELD) for item in board["blocked"]}
            for item in back:
                edit.move(item, "running",
                          {"needs": (park.get("needs") or {}).get(item) or held.get(item), QUOTA_HELD: None},
                          by="watchdog", why=quota_park_ended(park))
            if not _park_written(edit):
                return True
        if action == "clear":
            print(f"{items} taken off blocked on quota by someone else; the park is over")
        else:
            print(f"{quota_park_ended(park)}: {items} {'running again' if back else 'not parked'}; the cycle goes "
                  "on to resume the implementer's session")
        if not dry_run:
            st.pop("quota_park", None)
            st.pop("quota_rotation_asked", None)
            st["quota_resumed"] = max(park.get("at") or 0, st.get("quota_resumed") or 0)
            for key in ("idle_answer", "nudge_size", "nudge_fingerprint", "nudge_inputs"):
                st.pop(key, None)
            st["attempts"] = 0
            save_state(root, st)
        return False
    until = park.get("until")
    _FACTS["quota_park"] = {"items": park.get("items"), "until": until, "named": park.get("named")}
    wait = f"until {_when(until)}" if park.get("named") \
        else f"with no reset named; one nudge tries again {_when(until)}"
    if action == "park":
        if dry_run:
            print(f"DRY RUN: would park {items} on quota {wait}; not nudging")
            return True
        # A `needs:` the implementer wrote on a running item is kept, and given back when the park ends; an
        # item a lost park left blocked keeps the one it holds on its line, where it is parked again on a
        # fresh stop, rather than have it cleared (QUOTA-PARK-2).
        park["needs"] = {item["id"]: item["notes"]["needs"] for item in board["running"]
                         if item["id"] in park["items"] and item["notes"].get("needs")}
        park["needs"].update({item["id"]: item["notes"][QUOTA_HELD] for item in board["blocked"]
                              if item["id"] in park["items"] and item["notes"].get(QUOTA_HELD)
                              and item["id"] not in park["needs"]})
        for item in park["items"]:
            if said.get(item) != quota_needs(park):
                edit.move(item, "blocked", {"needs": quota_needs(park), QUOTA_HELD: park["needs"].get(item)},
                          by="watchdog", why="the implementer stopped on its usage limit")
        if not _park_written(edit):
            return True
        st["quota_park"] = park
        save_state(root, st)
        touch_quota_park(root, st, cfg)
        print(f"{items} parked on quota {wait}: the implementer stopped on its usage limit; not nudging")
        return True
    if park != standing and not dry_run:
        # A newer stop named another end: the board says the one that stands, and a person is told.
        for item in park.get("items") or ():
            if item in parked and said.get(item) != quota_needs(park):
                edit.move(item, "blocked", {"needs": quota_needs(park)}, by="watchdog",
                          why="a newer stop named another reset")
        if not _park_written(edit):
            return True
        st["quota_park"] = park
        save_state(root, st)
        touch_quota_park(root, st, cfg)
    print(f"{items} parked on quota {wait}; not nudging")
    return True


def _park_written(edit):
    """Write what the park moved on the board it read; False, said, when the board changed meanwhile.

    Nothing moved then, and nothing of the park is saved: the cycle stands down and the next one decides on
    the board as it stands (SLICE-LIFECYCLE-2).
    """
    try:
        edit.write()
    except A.BoardChanged:
        print("the board changed while the watchdog read it: nothing moved on quota this cycle, and the next "
              "cycle decides again on the board as it stands")
        return False
    return True


def quota_park_ended(park):
    """Why a park ended, in the words a cycle's trace gives it."""
    if park.get("rotated"):
        return f"keyflip moved the implementer's window to an account with headroom ({park['rotated']})"
    if park.get("went_on"):
        return "the transcript went on past the usage limit"
    if park.get("lost"):
        return "blocked on quota with no park standing, and nothing read says the limit stands"
    if park.get("named"):
        return f"the usage limit reset {_when(park.get('until'))}"
    return f"no reset was named, and the retry at {_when(park.get('until'))} is due: one nudge tries again"


def touch_quota_park(root, st, cfg=None):
    """Keep a standing park's alarm raised while its slice waits, as the architect's quota alarm is kept (QUOTA-PARK).

    Raised every cycle the park stands, whichever guard ends the cycle, it climbs the ladder and
    never lapses: told once, it went quiet two hours later and nothing told a person again, while
    a slice whose reset nobody named waited on. It rings once for what it says - the items and the
    words they stopped on - and again when those change. A park with a named reset turns red only
    once it outstands that reset, and is then held until the reset that stands; one with no reset
    named is red after the ladder's hour and mailed on red's schedule until it ends, since a person
    may be what ends it.
    """
    park = st.get("quota_park") if isinstance(st.get("quota_park"), dict) else None
    if not park or not park.get("items"):
        return False
    written = _written_in(root) if cfg is None else cfg
    items, until, named = ", ".join(park["items"]), float(park.get("until") or 0), bool(park.get("named"))
    red_after = None                      # the ladder's own hour
    if named:
        # Red an hour past its reset, not an hour after it began: a park that ends at its reset asks nothing of anyone.
        red_after = max(0.0, until - float(park.get("since") or until)) \
            + S.get(written, "alarms.red_after_minutes") * 60
    return notify(language.text(written, "alarm.quota-park-title", project=A.project_key(root), items=items),
                  language.text(written, "alarm.quota-park" if named else "alarm.quota-park-unknown",
                                error=str(park.get("text") or "")[:100], reset=_when(until), items=items),
                  root, key="quota-park", window=6 * 3600, audience="human", quiet_until=until if named else None,
                  red_after=red_after, what=f"{items}: {park.get('text')}")


# ---- a slice past the budget it was given (SLICE-BUDGET) ---------------------------------------
#
# The watchdog nags a slice that makes no progress and parks one whose window is spent, but nothing
# stopped it starting turn after turn on a slice that moved - just slowly, or expensively. What a
# slice spent was read only after the fact, by `polyctl gain`. A slice given a budget is parked when its
# current run spends past it, and polyctl never gives it more: the architect, or a person, does.

BUDGET_NEEDS = "budget"
BUDGET_WHY = "the slice spent past the budget it was given"


def budget_needs(reading):
    """The `needs:` a slice past its budget carries: the reading it is past."""
    return f"{BUDGET_NEEDS} ({reading})"


def _is_budget_park(row):
    """Whether a slice ledger row is the watchdog parking the slice on its budget."""
    needs = str(((row.get("notes") if isinstance(row.get("notes"), dict) else None) or {}).get("needs") or "")
    return (row.get("to") == "blocked" and row.get("by") == "watchdog"
            and (row.get("why") == BUDGET_WHY or needs == BUDGET_NEEDS or needs.startswith(f"{BUDGET_NEEDS} (")))


def budget_start(item_id, moves):
    """When the slice's current run started: its recorded budget grant, or None where no line authorizes it.

    A slice's first move to `running` starts its run, and a later move to `running` starts a new
    run only when a person, the architect, or the watchdog's quota-park resume makes it: the
    implementer blocking and resuming its own slice keeps the run it already had, so it cannot
    grant itself a fresh budget. A row moved by hand has no line (docs/slices.md), and a slice that
    left `running` in the ledger and was later moved back to `running` by hand, or that the
    watchdog parked on budget without a person or the architect starting it since, has no recorded
    start for its current run.
    """
    start, started, parked, running = None, False, False, False
    for row in moves:
        if row.get("slice") != item_id:
            continue
        to, by, at = row.get("to"), row.get("by"), row.get("at")
        stamp = (float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at)
                 else None)
        if to == "running":
            if by not in ("implementer", "watchdog", None) or (by == "watchdog" and not parked):
                start, started, parked, running = stamp, True, False, True
            elif not started:
                start, started, parked, running = stamp, True, False, True
            elif not parked:
                running = True
        elif _is_budget_park(row):
            parked, running = True, False
        else:
            running = False
    return start if running and not parked else None


def budget_runs(board, moves, cfg):
    """The running intervals [(start, end, closed)] of each implementer slice, from the slice ledger and board.

    A move to `running` opens an interval and a move elsewhere closes it. A slice that left `running`
    by hand - landing moves a slice to `done` by hand (docs/slices.md) - closes by the next start
    recorded for another slice, or stays open when none followed. An implementer slice on `running`
    with no recorded start is open from its last recorded departure from `running` (or the beginning
    of time), so its share of a turn's spend with another running slice is never guessed away.
    """
    items = {item["id"]: item for section in board.values() for item in section}
    running = {item["id"] for item in board["running"] if implementers_item(item, cfg)}
    events = [(row.get("slice"), row.get("to"), float(row["at"])) for row in moves
              if isinstance(row.get("slice"), str) and row.get("slice")
              and (row["slice"] not in items or implementers_item(items[row["slice"]], cfg))
              and isinstance(row.get("at"), (int, float)) and not isinstance(row.get("at"), bool)
              and math.isfinite(row["at"])]
    runs, opened, closed_at = {}, {}, {}
    for sid, to, at in events:
        if to == "running":
            if sid in opened:
                runs.setdefault(sid, []).append((opened[sid], at, True))
            opened[sid] = at
        elif sid in opened:
            runs.setdefault(sid, []).append((opened.pop(sid), at, True))
            closed_at[sid] = at
    for sid, lo in opened.items():
        if sid in running:
            runs.setdefault(sid, []).append((lo, float("inf"), False))
        else:
            later = [at for other, to, at in events if to == "running" and other != sid and at >= lo]
            runs.setdefault(sid, []).append((lo, later[0], True) if later else (lo, float("inf"), False))
    for sid in running - set(opened):
        runs.setdefault(sid, []).append((closed_at.get(sid, -float("inf")), float("inf"), False))
    return runs


def _read_transcript_records(msgs):
    """The implementer's transcript records; raises when the transcript store is missing or fails to read."""
    if not msgs or not os.path.exists(msgs):
        raise OSError("the transcript could not be read")
    if isinstance(msgs, A.DatabaseTail):
        declared = msgs.record
        table, session_key = A._store_name(declared.get("table")), A._store_name(declared.get("session_key"))
        order = A._store_name(declared.get("order")) or A._store_name(declared.get("time"))
        if not (msgs.session and table and session_key and order):
            raise OSError("the transcript could not be read")
        connection = msgs._connect()
        if connection is None:
            raise OSError("the transcript could not be read")
        try:
            connection.execute(
                f"SELECT 1 FROM {table} WHERE {session_key} = ? ORDER BY {order} DESC LIMIT 1",
                (msgs.session,),
            ).fetchall()
            children = A._block(declared, "children")
            child_table = A._store_name(children.get("table"))
            child_key = A._store_name(children.get("key"))
            child_parent = A._store_name(children.get("parent_key"))
            child_order = A._store_name(children.get("order")) or A._store_name(children.get("time"))
            child_session = A._store_name(children.get("session_key")) or child_key
            if child_table and children.get("as") and child_key and child_parent and child_order:
                connection.execute(
                    f"SELECT 1 FROM {child_table} WHERE {child_session} = ? ORDER BY {child_order} ASC LIMIT 1",
                    (msgs.session,),
                ).fetchall()
        finally:
            connection.close()
        return A.read_tail(msgs, 400_000_000)
    with A._open_regular(msgs) as fh:
        size = os.fstat(fh.fileno()).st_size
        fh.seek(max(0, size - 400_000_000))
        blob = fh.read()
    recs = A.read_tail(msgs, 400_000_000)
    if not recs and blob.strip():
        raise OSError("the transcript could not be read")
    return recs


def _read_subagent_records(path):
    """A subagent transcript's records; raises when the subagent transcript fails to read."""
    with A._open_regular(path) as fh:
        blob = fh.read()
    recs = A.subagent_records(path)
    if not recs and blob.strip():
        raise OSError("the transcript could not be read")
    return recs


class SpendMissing(ValueError):
    """Why the implementer's spend cannot be told, in the words a park's reading carries."""


def _run_usage(root, cfg, start, readings, counted):
    """(unit, [(window_start, at, grown)]) of every session the implementer held since `start`, the current one first;
    raises when one of them cannot be read or counts in another unit (FAB-851).

    The sessions are those `note_held_session` recorded: the one held when the run started and each after it. A
    session that came and went between two watchdog cycles is on no record. With none on record for the start - a
    slice an older polyctl started, a record cut short - the first one known must have begun before the run did, or
    what was spent before it is missing. `readings` keeps each session read once for the slices of one
    cycle, and `counted` each response charged once, however many transcripts hold a copy of it.
    """
    try:
        rows = A.held_sessions(root)
    except (OSError, ValueError):
        raise SpendMissing("the record of the implementer's sessions could not be read") from None
    # Both are whole seconds, so of the lines of the start's own second the first is the one it was made with.
    at_start = next((n for n, row in enumerate(rows) if row["at"] == start),
                    max((n for n, row in enumerate(rows) if row["at"] < start), default=None))
    rows, now = rows[at_start or 0:], A.held_session(cfg)
    earlier, known = [], {(now["adapter"], now["session"])}
    held = [row for row in rows if not (row.get("session") is None and row.get("how") == "none")]
    # The implementer can have gone back to the session it began in: that one opens the record, not the one after it.
    opener = 0 if not held or (held[0].get("adapter"), held[0].get("session")) in known else 1
    for row in held:
        ident = (row.get("adapter"), row.get("session"))
        if ident not in known:
            known.add(ident)
            earlier.append(row)

    def read(ident, cfg, msgs):
        if ident not in readings:
            try:
                readings[ident] = _usage_events(cfg, msgs, counted)
            except Exception as exc:
                readings[ident] = exc
        if isinstance(readings[ident], Exception):
            raise readings[ident]
        return readings[ident]

    found = [read((now["adapter"], now["session"]), cfg, A.session_paths(cfg)[0])]
    for row in earlier:
        if not row.get("session"):
            raise SpendMissing("a session the implementer held earlier in the run could not be told")
        block = {key: row.get(key) for key in ("adapter", "session", "cwd", "workspace_hash") if row.get(key)}
        before = {"root": root, "implementer": block}
        try:
            found.append(read((row.get("adapter"), row["session"]), before,
                              A.role_session_paths(before, "implementer")[0]))
        except SpendMissing:
            raise
        except Exception as exc:
            print(f"an earlier session of the implementer could not be read ({exc})")
            raise SpendMissing("the transcript of an earlier session of the run could not be read") from None
    unit, events, first = found[0][0], [], found[opener][2]
    if at_start is None and (first is None or first > start):
        raise SpendMissing("no record of the implementer's session when the run started")
    for spent_in, seen, _ in found:
        seen = [event for event in seen if event[1] >= start]
        if seen and spent_in != unit:
            raise SpendMissing(f"an earlier session of the run spent in {spent_in}, and the current one in {unit}")
        events += seen
    return unit, events


def _session_usage(msgs, shape, usage, counted):
    """([(window_start, at, grown)], when it began) from the transcript of one session."""
    recs = _read_transcript_records(msgs)
    turn, events, when, began = None, [], None, None
    for rec, subagent in A.with_subagents(recs, shape, msgs, read=_read_subagent_records):
        when = A._ledger_time(A.record_time(rec, shape)) or when
        began = when if began is None else began
        kind = A.record_kind(rec, shape)
        turn, opened = A.next_turn(turn, rec, shape, subagent)
        if opened:
            turn["at"] = when
            turn["steps"] = 0
        body = A.record_body(rec, shape)
        if body is None or kind != usage["type"] or A.in_place_reply(rec, shape):
            continue
        turn = {"at": when, "steps": 0} if turn is None else turn
        grown = A.add_usage(turn, body, usage, counted, subagent)
        if when is not None and grown > 0:
            steps = turn.get("steps", 0)
            lo = (when if usage["reading"] == "per-response" or steps > 0
                  else (turn.get("at") if turn.get("at") is not None else when))
            events.append((lo, when, float(grown)))
            turn["at"] = when
            turn["steps"] = steps + 1
    return events, began


def _usage_events(cfg, msgs, counted):
    """(unit, [(window_start, at, grown)], when it began) from one of the implementer's transcripts, in the unit its
    adapter declares.

    Each usage record is read in its turn (`next_turn`, `add_usage`), so per-response records and
    later records of a turn that already wrote usage before a slice started count from the slice's
    start onwards, and a whole-turn usage summary whose turn opened before the start and closed after
    it keeps its turn opening time (`window_start < start`) and is charged in full to the slice when no
    other slice ran in that span. Replies the harness wrote in the model's place (`in_place_reply`)
    count nothing, and an adapter that declares no usage telemetry or a transcript store that fails to
    read raises so a spend budget never passes silently. A subagent that is a session of its own in
    the same store (`transcript.subagent_sessions`) is read as one, and what it spent counts.
    """
    adapter = A.implementer_adapter(cfg)
    shape = A.transcript_shape(adapter)
    usage = shape["usage"]
    unit = shape["unit"] or "unit"
    if not usage:
        name = A.implementer_adapter_id(cfg) or str((cfg.get("implementer") or {}).get("adapter") or "unknown")
        raise SpendMissing(f"adapter {name!r} declares no transcript usage telemetry")
    events, began = _session_usage(msgs, shape, usage, counted)
    for child in msgs.descendant_tails() if isinstance(msgs, A.DatabaseTail) else []:
        events += _session_usage(child, shape, usage, counted)[0]
    return unit, events, began


def budget_spend_for(item_id, start, runs, events):
    """(spent, shared) for `item_id`'s run since `start`: what it spent alone, and which slices shared a turn's spend."""
    spent, shared = 0.0, []
    for lo, when, grown in events:
        if when < start:
            continue
        span = max(lo, start)
        active = sorted(sid for sid, intervals in runs.items()
                        if any(r_lo <= when and (span < r_hi if closed else span <= r_hi)
                               for r_lo, r_hi, closed in intervals))
        if len(active) > 1 and item_id in active:
            for sid in active:
                if sid not in shared:
                    shared.append(sid)
        elif active == [item_id] or not active:
            spent += grown
    return spent, shared


def budget_reading(minutes, minute_budget, spent, unit, spend_budget, spend_missing=None):
    """The reading a park writes: each budget the run is past or could not be read against."""
    parts = []
    if spend_budget:
        if spend_missing:
            parts.append(spend_missing)
        elif spent is not None and spent > spend_budget:
            parts.append(f"spent {spent:g} {unit} of {spend_budget:g}")
    if minute_budget and minutes > minute_budget:
        whole = max(int(minutes), int(minute_budget) + 1)
        parts.append(f"{whole}m of {minute_budget}m")
    return "; ".join(parts)


def _committed_project_config(root):
    """The project `.polyctl/config.json` from `HEAD`, or `{}` when no committed config can be read."""
    if not root:
        return {}
    try:
        raw = json.loads(A._git_output(root, "show", "HEAD:.polyctl/config.json") or "{}")
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def _effective_slice_budgets(root, cfg):
    """(minute_budget, spend_budget) holding the tightest positive caps across config, HEAD, and machine settings.

    A cap the implementer cannot move is the machine settings' cap, outside the tree. A cap
    committed in `.polyctl/config.json` counts while `HEAD` shows it, and is no guard against an
    implementer that moves `HEAD` or breaks the git read (which reads as no committed cap); a
    person widens or switches off a cap with `0` where it is set.
    """
    committed = _committed_project_config(root)
    out = {}
    for key, kind in (("slice_budget_minutes", int), ("slice_budget_spend", float)):
        candidates = [S.get(cfg, key), S.get({}, key)]
        if key in committed and S.usable(key, committed[key]):
            candidates.append(kind(committed[key]))
        positive = [kind(val) for val in candidates if val and val > 0]
        out[key] = min(positive) if positive else kind(0)
    return out["slice_budget_minutes"], out["slice_budget_spend"]


def slice_budget(root, cfg, dry_run=False, now=None):
    """Park the implementer's running slices that spent past their budget or lack a reading it needs (SLICE-BUDGET).

    A budget is per run, not per slice: `slice_budget_minutes` of wall time and `slice_budget_spend`
    of the implementer's own spend - in the unit its adapter's transcript records, in every session it held
    in the run (`_run_usage`) - since the slice's newest recorded move to running, including the spend of the
    turn that started it (charged in full when a whole-turn usage summary opened before the start and closed
    after it), attributed to the slice running then. A slice blocked on quota and resumed starts a new run, and one a person starts
    again gets its budget again.

    The guard fails closed: every reading a configured budget cannot make - no recorded start, an
    unreadable slice ledger, a transcript store that fails to read, spend that overlapping slices make
    unattributable, or usage the adapter does not report for a spend cap - parks the slice with
    `needs: budget (<reading>)`, by the watchdog, and tells the architect; it never reads a missing
    reading as zero or as within budget. The implementer may not lift a watchdog's block, and nothing
    resumes it by itself: only the architect's or a person's `polyctl slice start` does, and the run the
    budget counts from starts again there. Nothing is read when no budget is set.
    """
    now = time.time() if now is None else now
    minute_budget, spend_budget = _effective_slice_budgets(root, cfg)
    if not minute_budget and not spend_budget:
        return False
    edit = A.BoardEdit(root)
    running = [item for item in edit.board["running"] if implementers_item(item, cfg)]
    try:
        moves = A.slice_moves(root)
    except Exception as exc:
        if not running:
            print(f"the slice ledger could not be read ({exc}); no slice can be judged against its budget, "
                  "so not nudging")
            return True
        print(f"the slice ledger could not be read ({exc}); parking {', '.join(item['id'] for item in running)}")
        overdue = [(item["id"], "the slice ledger could not be read") for item in running]
        held = {}
        for item in running:
            prior_needs = item["notes"].get(A.HELD_NEEDS) or item["notes"].get("needs")
            held[item["id"]] = None if str(prior_needs or "").startswith(f"{BUDGET_NEEDS} (") else prior_needs
        moves = None
    if moves is not None:
        if not running:
            return False
        starts = [(item, budget_start(item["id"], moves)) for item in running]
        runs = budget_runs(edit.board, moves, cfg) if spend_budget else {}
        overdue, held, readings, counted = [], {}, {}, {}
        for item, start in starts:
            if start is None or start > now:
                reading = "no recorded start"
            else:
                minutes = max(0.0, (now - start) / 60.0)
                spent, spend_missing, unit = None, None, None
                if spend_budget:
                    try:
                        unit, events = _run_usage(root, cfg, start, readings, counted)
                    except SpendMissing as exc:
                        spend_missing = str(exc)
                    except Exception as exc:
                        spend_missing = "the transcript could not be read"
                        print(f"{item['id']}: its spend could not be read ({exc}); parking")
                    else:
                        spent, shared = budget_spend_for(item["id"], start, runs, events)
                        if shared:
                            spent = None
                            spend_missing = f"spend cannot be attributed across {', '.join(shared)}"
                reading = budget_reading(minutes, minute_budget, spent, unit, spend_budget,
                                         spend_missing=spend_missing)
            if reading:
                overdue.append((item["id"], reading))
                prior_needs = item["notes"].get(A.HELD_NEEDS) or item["notes"].get("needs")
                held[item["id"]] = None if str(prior_needs or "").startswith(f"{BUDGET_NEEDS} (") else prior_needs
        if not overdue:
            return False
    _FACTS["slice_budget"] = {"items": [item for item, _ in overdue],
                              "readings": {item: reading for item, reading in overdue}}
    readings = "; ".join(f"{item}: {reading}" for item, reading in overdue)
    if dry_run:
        print(f"DRY RUN: would park {readings} on the budget it was given; not nudging")
        return True
    for item, reading in overdue:
        edit.move(item, "blocked", {"needs": budget_needs(reading), A.HELD_NEEDS: held.get(item)},
                  by="watchdog", why=BUDGET_WHY)
    if moves is None:
        edit.moves.clear()
    try:
        edit.write()
    except A.BoardChanged:
        print("the board changed while the watchdog read it: nothing moved on budget this cycle, and the next "
              "cycle decides again on the board as it stands")
        return True
    names = ", ".join(item for item, _ in overdue)
    notify(language.text(cfg, "alarm.slice-budget-title", project=A.project_key(root), items=names),
           language.text(cfg, "alarm.slice-budget", reading=readings),
           root, key="slice-budget", window=6 * 3600, audience="architect", what=readings)
    print(f"{names} parked on the budget it was given ({readings}); not nudging")
    return True


def main():
    # What a cycle decided is printed, board titles and mail subjects included, to a terminal, a pipe
    # or the log a scheduled job keeps: in UTF-8, whatever the platform's code page (#71).
    A.utf8_streams()
    p = argparse.ArgumentParser()
    p.add_argument("--root", required=True)
    p.add_argument("--idle-minutes", type=float, default=None,
                   help="default: the project's watchdog.idle_minutes setting")
    p.add_argument("--dry-run", action="store_true")
    # The default prompt encodes two rules learned the expensive way. Park-and-
    # continue: a blocked slice must not stop the run, because the architect can
    # hit a quota limit and the human can be away. And a pointer to one canonical
    # authority file: when "what may I do" is spread across mail, a prompt and
    # months-old instructions, an agent facing an apparent conflict refuses and
    # waits — which is safe, and cost this project four hours with 7,000 lines of
    # finished work sitting uncommitted.
    p.add_argument("--prompt", default=None, help="default: the project's nudge, in its language")
    args = p.parse_args()
    return run(args)


CYCLE_LOCK = A.PROJECT_FILES["watchdog-cycle-lock"]


def run(args):
    """One cycle, traced and — unless dry — recorded.

    Live cycles take a per-project lock first. The scheduled job and `polyctl catchup`
    both ran a cycle, both passed the process scan before either spawned, and both
    resumed the implementer: the two-writer incident the scan exists to prevent.
    A cycle that finds the lock held stands down.
    """
    _TRACE.clear()
    _FACTS.clear()
    root = os.path.abspath(os.path.expanduser(args.root))
    if getattr(args, "idle_minutes", None) is None:
        args.idle_minutes = S.get(A.load_config(root), "watchdog.idle_minutes")
    started = time.time()
    if args.dry_run:
        try:
            return _cycle(args, root)
        finally:
            record_cycle(root, args, started)
    from .storage import LedgerLockTimeout, _exclusive_lock
    key = A.project_key(root)
    lock = os.path.join(STATE_DIR, CYCLE_LOCK.format(key=key))
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with _exclusive_lock(lock, timeout=0):
            try:
                A.bound_observation_logs(root, STATE_DIR, busy=_logs_written(root))   # every store is bounded (#50)
            except OSError:
                pass
            try:
                code = _cycle(args, root)
                args.ran = True               # this process's cycle ran to its end (catchup reads it)
                return code
            finally:
                record_cycle(root, args, started)
    except LedgerLockTimeout as exc:
        if getattr(exc, "path", lock) != lock:
            # A lock the cycle took inside it was held too long: no other cycle, and standing down hid it (WATCHDOG-LOCK).
            print(f"the cycle could not take {exc.path} in time; it ends here, and the next cycle tries again")
            return 1
        print("another watchdog cycle is running for this project; standing down")
        return 0


def _cycle(args, root):
    """Run one cycle with dry-run effects suppressed across nested helpers.

    A resume notice the cycle owes is sent here, once every guard has had its say and
    whichever of them ended the cycle (RESUME-QUIET). A process table the platform could
    not read ends the cycle at the guard that asked it (WINDOWS-TABLE-CLOSED).
    """
    token = _DRY_RUN.set(bool(args.dry_run))
    resuming = _RESUME.set(None)
    try:
        return _cycle_impl(args, root)
    except TableUnreadable as exc:
        return _stand_down_unseen(root, exc)
    finally:
        owed = _RESUME.get()
        _RESUME.reset(resuming)
        try:
            if owed is not None:
                announce_resume(root, owed, dry_run=bool(args.dry_run))
        except Exception as exc:                 # a notice that fails must not take the cycle's record
            _note_above_verdict(f"the resume notice was not sent: {type(exc).__name__}: {str(exc)[:120]}")
        finally:
            _DRY_RUN.reset(token)


def _stand_down_unseen(root, exc):
    """End a cycle that could not read the process table: it starts, wakes and reaps nothing, and a person is told
    why (WINDOWS-TABLE-CLOSED).

    Every guard that keeps a second turn out of a tree, a second architect out of a session and a
    person's session out of the reaper asks the table what runs. A table the platform could not read
    - on Windows, a PowerShell that was missing or did not answer - was an empty one, and each of those
    guards read it as nothing running. The alarm rings once for the platform it names and climbs as
    any other while the table stays unread.
    """
    try:
        notify(f"{A.project_key(root)}: the process table cannot be read",
               f"{exc}. Until it can see what runs in the tree the watchdog starts no turn, wakes nobody and "
               "reaps nothing.", root, key="process-table-unreadable", window=6 * 3600, audience="human",
               what=f"unreadable on {exc.platform}")
    except Exception as told:
        print(f"the alarm for the process table could not be raised ({type(told).__name__})")
    print(f"{exc}; this cycle starts no turn, wakes nobody and reaps nothing, and the next cycle looks again")
    return 1


def _sample_credits(root, st, adapter_id, project, now=None):
    """Read the implementer's own credit account at most once per half hour and act on it.

    Exhaustion is reported from the reading itself, on the first observation: a
    projection has nothing to say once the plan has already run out, which is the
    moment it matters. The burn rate still warns ahead of it. A reading that cannot
    be taken is recorded as a broken check, which `polyctl doctor` shows, instead of
    being skipped: a silent check and a passing check must never look the same. A
    failed attempt waits the same half hour before the next one.

    Either alarm has a known end, the reset the reading names, so it is mailed once
    and held until then (#40). Raised without it, an exhausted plan whose reset was
    ten days away mailed every six hours. What it says - run out, or will - is named
    per account, so the day a projection comes true is still told (NOTICE-NOISE).

    The account is the one the package's adapter of `adapter_id`, the implementer's,
    declares a lookup for (ACCOUNT-READERS). The first shipped adapter's was read whatever
    the implementer ran, once a layer the implementer can write said its adapter bills
    through an API: an implementer on a harness that bills no account polyctl can read was
    sampled, and alarmed, on another harness's. It has no samples and no credits alarm
    now. A sample and a broken check name the adapter they were read through, and only
    that adapter's samples project its burn rate.
    """
    now = now or time.time()
    if now - max(st.get("last_credit_sample", 0), st.get("last_credit_attempt", 0)) <= 1800:
        return
    if not A.usage_api(adapter_id):
        return
    try:
        acct = A.account_usage(adapter_id=adapter_id)
    except Exception as exc:
        acct = {"error": f"the usage check raised {type(exc).__name__}"}
    if acct is None:
        acct = {"error": "the declared usage lookup returned no reading; check the CLI's login and retry"}
    st["last_credit_attempt"] = now
    if not acct.get("limit"):
        reason = acct.get("error") or ("the CLI's token has expired" if acct.get("expired")
                                       else "the provider returned no credit limit")
        st["credit_check_problem"] = {"at": int(now), "reason": reason, "adapter": adapter_id}
        save_state(root, st)
        return
    st.pop("credit_check_problem", None)
    A.record_credit_sample(root, acct.get("used", 0), acct["limit"], acct.get("reset_at"),
                           account=acct.get("account"), adapter=adapter_id)
    st["last_credit_sample"] = now
    save_state(root, st)
    used, limit = float(acct.get("used") or 0), float(acct["limit"])
    if used >= limit:
        reading = A.notice_evidence("credit_reading", [
            {"value": f"{used:.0f}/{limit:.0f}", "at": int(now),
             "source": f"GetUsageLimits, account {acct.get('account')}"}])
        notify(f"{project}: credits exhausted",
               f"{used:.0f}/{limit:.0f} used; the plan is spent and only overage, if enabled, runs "
               f"until the reset. New account (keyflip) or `polyctl features off …`", root,
               key="credits-exhaust", window=6 * 3600, audience="human", level="red", evidence=reading,
               quiet_until=credit_reset(acct.get("reset_at"), now), what=credits_told("exhausted", acct.get("account")))
        return
    br = A.burn_rate(root, adapter_id)
    if br and br["before_reset"]:
        evidence = A.notice_evidence("burn_rate", [
            {"value": f"{sample['used']:.0f}/{sample['limit']:.0f}", "at": sample.get("at"),
             "source": f"GetUsageLimits, account {sample.get('account')}"} for sample in br["samples"]])
        notify(f"{project}: credits run out {time.strftime('%d %b', time.localtime(br['exhausts_at']))}",
               f"{br['used']:.0f}/{br['limit']:.0f} at {br['per_day']:.0f}/day; the reset is later. "
               f"New account (keyflip) or `polyctl features off …`", root, key="credits-exhaust",
               window=6 * 3600, audience="human", level="red", evidence=evidence,
               quiet_until=credit_reset(br.get("reset_at"), now), what=credits_told("projected", br.get("account")))


def credit_reset(value, now=None):
    """The reset a credit reading names, in epoch seconds; None when it names none it can mean (NOTICE-NOISE).

    The provider gives seconds. A date string or milliseconds is no known end: an alarm
    held on a misread date would stay silent long past the day it should have spoken,
    while one without a known end only repeats. A reset already past holds nothing.
    """
    now = time.time() if now is None else now
    try:
        reset = float(value)
    except (TypeError, ValueError):
        return None
    return reset if 0 < reset <= now + 400 * 86400 else None


def credits_told(kind, account):
    """What a credits alarm says, for the ladder: run out or projected, and whose (NOTICE-NOISE)."""
    return f"{kind}:{account or 'unnamed'}"


def escalate_open_decisions(root, project, dry_run=False, now=None, since=0):
    """A decision nobody has answered reaches a person (#20).

    Fifteen minutes after it was asked (`decisions.human_after_minutes`) it rings
    orange on the human channel, once for the decision it names, and the alarm ladder
    turns it red after its hour and mails on red's schedule until it is answered. The wake
    is not waited for: on 2026-09-07 a decision stood three hours while the only
    notice about it was held for an architect that never came. An answered
    decision stops being raised and its alarm ends on its own. Returns the ids
    that are ringing. One asked before a resume waits from the resume (`since`),
    not from before the silence (RESUME-QUIET).
    """
    now = time.time() if now is None else now
    ringing = []
    wait = S.get(A.load_config(root), "decisions.human_after_minutes") * 60
    for decision in A.decisions(root, "open"):
        asked = decision.get("asked_at") or 0
        if not asked or now - max(asked, since) < wait:
            continue
        ringing.append(decision.get("id"))
        if dry_run:
            print(f"DRY RUN: would ring a person about decision {decision.get('id')}")
            continue
        ring_decision(root, project, decision, now=now)
    return ringing


def decision_told(decision):
    """What an open decision's alarm says, for the ladder: which decision, and its question (NOISE-REPEATS)."""
    return f"{decision.get('id')}: {' '.join(str(decision.get('question') or '').split())[:120]}"


def ring_decision(root, project, decision, now=None, why=None):
    """Raise an open decision's own alarm, `decision-open:<id>`: its question and how to answer it (NOISE-REPEATS).

    It rang every hour, and the anomaly's "needs you" told the same decision beside it: one
    decision nobody answered reached the desktop and the phone 23 times in a day and was
    mailed under both keys. Now it rings once for the decision it names and climbs the ladder;
    another decision is another alarm, and is told. `why` says why no architect acts on it,
    when that is why it rings before its time.
    """
    now = time.time() if now is None else now
    did = decision.get("id")
    return notify(f"{project}: decision waiting",
                  f"{did}: {str(decision.get('question') or '')[:120]} — open "
                  f"{int((now - (decision.get('asked_at') or now)) / 60)}m; polyctl answer {did} <key>"
                  + (f" — no architect will act on it: {why}" if why else ""),
                  root, key=f"decision-open:{did}", window=3600, audience="human", what=decision_told(decision))


def report_ungranted_commits(root, project):
    """Tell a person about commits whose tree no grant bound, every cycle while they stand (#109).

    A harness granted every tool can run `git commit --no-verify`, and nothing in
    its grant keeps that out. The landed-tree check cannot stop such a commit; run
    every cycle, it makes one visible within a cycle.

    It was told to the architect, as a notice row nobody sends - recorded, never rung,
    hidden by `polyctl notices` - about the newest 20 commits, and not in a cycle that ended
    for want of an implementer or a transcript (the review of ATTACK-SUITE). It is now
    the alarm the scheduled doctor raises for the same finding, `landed-without-grant`,
    to a person, saying what `A.landed_without_grant` says: it rings the desktop and
    the phone once for the commits it names, climbs to red and mails while they stand,
    and rings again when others land; a check that cannot run is that alarm too, saying
    why (LEDGER-HISTORY). Returns what it said, or None.
    """
    told = A.landed_without_grant(root)
    if told:
        notify(f"{project}: landed without a grant", told, root, key="landed-without-grant", window=6 * 3600,
               audience="human", what=told)
    return told


# ---- after a silence: one notice, and clocks that restart (RESUME-QUIET) ----------------------

def _span(seconds):
    """How long a silence lasted, in the unit it is read in: 14d, 5h, 40m."""
    seconds = max(0, int(seconds))
    if seconds >= 2 * 86400:
        return f"{seconds // 86400}d"
    if seconds >= 2 * 3600:
        return f"{seconds // 3600}h"
    return f"{seconds // 60}m"


def _when(at):
    return time.strftime("%d %b %H:%M", time.localtime(float(at or 0)))


def _note_above_verdict(line):
    """A line decided after the verdict was printed, kept above it: a trace ends on its verdict."""
    _TRACE.insert(max(len(_TRACE) - 1, 0), line)
    _builtins.print(line)


def _markdown_plain(text):
    """Text Telegram's Markdown shows as written: one stray underscore in a key loses the whole message."""
    return re.sub(r"([_*`\[])", r"\\\1", str(text))


def _tell_phone(root, text):
    """A courtesy line to the phone; after a silence it joins the resume notice instead (RESUME-QUIET)."""
    resuming = _RESUME.get()
    if resuming is not None:
        resuming["folded"].append({"key": "", "title": "", "msg": text.replace("*", ""), "audience": "architect"})
        return
    try:
        from . import telegram
        telegram.send(text, root)
    except Exception:
        pass                                # a phone being unreachable is not a failure
    try:
        from . import ntfy
        ntfy.send(text, root)
    except Exception:
        pass


def _handoff_quiet():
    """What `polyctl handoff` is also given: after a silence its note is written, not sent (RESUME-QUIET)."""
    resuming = _RESUME.get()
    if resuming is None:
        return []
    resuming["folded"].append({"key": "", "title": "", "msg": "a handoff note was written to the mailbox, not sent",
                               "audience": "architect"})
    return ["--no-send"]


def resume_after(root, cfg, silence, dry_run=False, now=None):
    """The resume this cycle belongs to: {"at", "since", "quiet", "carried", "snoozes", "announced"}, or None.

    On 2026-09-17 an owner switched one project's watchdog and doctor jobs off for two
    weeks, because they kept ringing about an implementer that had run out of credits.
    Every record stayed on disk with its date. Rebuilt in a temporary project, the first
    cycle back mailed an unread request red at once, rang an open decision on the desktop
    and the phone, announced a red alarm as no longer raised although it still stood,
    mailed the credits alarm whose snooze had ended while nothing ran, and told the phone
    it had woken the architect; an hour later the decision mailed too. Each was measured
    as if the watchdog had been watching all along.

    A cycle that follows more than `watchdog.resume_gap_hours` without one, read from the
    heartbeat the last cycle left, is a resume. It records when it began, how long the
    silence was, and what the silence carried: the alarm episodes nothing raised for the
    gap (or for the quiet that ends an episode, when that is shorter) and the snoozes that
    ended in it. A heartbeat that cannot be written must not make every cycle a resume, so
    another needs as long again after this one. A dry run writes nothing.
    """
    now = time.time() if now is None else now
    gap = S.get(cfg, "watchdog.resume_gap_hours") * 3600
    st = load_state(root)
    resume = st.get("resume") if isinstance(st.get("resume"), dict) else None
    if silence is None or silence <= gap or now - float((resume or {}).get("at") or 0) <= gap:
        return resume
    project, since, quiet = A.project_key(root), now - silence, min(gap, A._alarm_reset_after())
    carried = []
    for name, episode in sorted(A.load_alarms().items()):
        owner, _, key = name.partition(":")
        if owner == project and isinstance(episode, dict) and now - float(episode.get("last") or 0) > quiet:
            carried.append(dict({field: episode.get(field) for field in
                                 ("title", "level", "ring", "first", "last", "count", "red_sent",
                                  "quiet_until")}, key=key))
    snoozes = []
    for name, snooze in sorted(A.load_alarm_snoozes().items()):
        owner, _, key = name.partition(":")
        if owner == project and isinstance(snooze, dict) and since < float(snooze.get("until") or 0) <= now:
            snoozes.append({"key": key, "until": snooze.get("until"), "by": snooze.get("by"),
                            "why": snooze.get("why")})
    resume = {"at": now, "since": since, "quiet": quiet, "carried": carried, "snoozes": snoozes, "announced": None}
    if not dry_run:
        st["resume"] = resume
        save_state(root, st)
    return resume


def resume_ended(root, cfg, resume, now=None):
    """The keys of what the silence carried whose own known end has passed: none of them stands (CATCHUP-POLISH).

    An episode raised with a known end - credits until the reset their reading named, the
    architect's quota until it comes back - says nothing of what holds after that end. An
    episode raised before episodes kept their end carries none, so the credits alarm's end is
    also read from the implementer's last reading before this cycle: a reading whose own reset
    has passed says nothing of the plan after it, as a spent one is no credits finding
    (OCT1-FIXES). Rehearsing the catch-up planned for 2026-10-01, with the jobs back six hours
    after the plan reset and the usage unreadable, the resume notice named the credits as
    standing, from the episode the silence carried and from the snooze that ended in it. What
    this cycle raises was measured now, and it stands whatever this says.
    """
    now = time.time() if now is None else now
    ended = {episode["key"] for episode in resume.get("carried") or []
             if 0 < float(episode.get("quiet_until") or 0) <= now}
    try:
        readings = [row for row in A.credit_samples(root, A.implementer_adapter_id(cfg))
                    if float(row.get("at") or 0) < int(resume.get("at") or now)]
    except Exception:
        readings = []
    reset = credit_reset(readings[-1].get("reset_at"), now) if readings else None
    if reset is not None and reset <= now:
        ended.add("credits-exhaust")
    return ended


def resume_items(root, cfg, st, resume, folded, now=None, told=()):
    """What stands at a resume, one entry per condition: {"key", "audience", "lines", "red"}.

    From the cycle that ran - every notice it would have rung, with the audience its own
    check declared - and from the records the silence left. A record read here keeps the
    audience its check gives it elsewhere: an alarm episode, a snooze, a decision, deferred
    work, a hold and an implementer with nothing to do are a person's; an unseen decision
    request is first the architect's (#30). An entry without a key is something the cycle
    did; it is told, never named. A condition a person has snoozed stays off the notice as
    it stays off every channel (#108). What the silence carried is not named once its own known
    end has passed, and an unseen request another alarm to a person tells is named under that
    alarm alone (CATCHUP-POLISH).
    """
    now = time.time() if now is None else now
    project = A.project_key(root)
    items = {}
    # What ended in the silence is not named, nor a request an alarm to a person tells (CATCHUP-POLISH).
    unnamed = resume_ended(root, cfg, resume, now) | {f"unseen:{name}" for name in told}

    def add(key, audience, line, red=False, what=None):
        if key and A.alarm_snoozed(project, key, now):
            return
        item = items.setdefault(key, {"key": key, "audience": audience, "lines": [], "red": False})
        item["audience"] = "human" if "human" in (item["audience"], audience) else audience
        item["red"] = item["red"] or red
        if what is not None:
            item["what"] = what                  # what the notice tells of it, for the ladder (NOTICE-NOISE)
        line = " ".join(str(line).split())[:240]
        if line and line not in item["lines"]:
            item["lines"].append(line)

    for note in folded:
        subject = str(note.get("title") or "").split(": ", 1)[-1]
        add(note.get("key") or "", note.get("audience") or "human",
            f"{subject}: {note.get('msg')}" if subject else note.get("msg"), red=note.get("ring") == "red",
            what=note.get("what"))
    for episode in (episode for episode in resume.get("carried") or [] if episode["key"] not in unnamed):
        add(episode["key"], "human", f"stood when the silence began: {episode.get('ring') or episode.get('level')} "
            f"since {_when(episode.get('first'))}, last raised {_when(episode.get('last'))}"
            + (f", mailed {_when(episode['red_sent'])}" if episode.get("red_sent") else ""))
    for snooze in (snooze for snooze in resume.get("snoozes") or [] if snooze["key"] not in unnamed):
        add(snooze["key"], "human", f"its snooze ended {_when(snooze.get('until'))} "
                                    f"({snooze.get('by')}: {snooze.get('why')})")
    # Each record is read on its own: one that cannot be read must not cost the notice the rest.
    try:
        for message in A.unseen_messages(root, cfg):
            if message["class"] == "needs-decision" and f"unseen:{message['id']}" not in unnamed:
                add(f"unseen:{message['id']}", "architect",
                    f"a decision request nobody has been shown, written {_when(message['at'])}")
    except Exception:
        pass
    try:
        for decision in A.decisions(root, "open"):
            add(f"decision-open:{decision.get('id')}", "human", f"open since {_when(decision.get('asked_at'))}: "
                                                                f"{str(decision.get('question') or '')[:120]}")
    except Exception:
        pass
    try:
        for row in A.deferred_open(root):
            add(f"deferred:{row.get('kind')}", "human", f"deferred since {_when(row.get('at'))}: "
                                                        f"{row.get('reason') or '?'}; polyctl catchup replays it")
    except Exception:
        pass
    held = A.hold_state(root)
    if held:
        add("hold-standing", "human", f"held by {held.get('by')} since {_when(held.get('at') or now)}: "
                                      f"{held.get('reason') or ''}")
    idle = st.get("idle_answer")
    if isinstance(idle, dict):
        add("idle-answer", "human", f"no nudges since {_when(idle.get('since') or now)}: the implementer "
                                    "answered its last one with nothing")
    return sorted(items.values(), key=lambda item: (not item["key"], item["audience"] != "human"))


def announce_resume(root, owed, dry_run=False, now=None):
    """Send the one notice a resume owes, naming once each condition that stands (RESUME-QUIET).

    It goes to the widest audience among what it names: a person when anything it names is
    a person's, since a person can act on the architect's business while the architect
    cannot lift a hold, end a snooze or buy credits; a person too when all of it is the
    architect's but no architect is going to read it (#69); otherwise the architect,
    through its mailbox. It uses the orange channels and never e-mail, so it is
    never louder than what it names (#40). It is the ring of each condition it names for
    that condition's own window, and a red it names counts as told, so the next cycle does
    not ring or mail again what the notice has just said. The resume counts as announced
    before anything here can fail and whatever a channel answers: a notice left owed would
    keep gathering alarms, cycle after cycle, into a notice that never goes.
    """
    now = time.time() if now is None else now
    resume = owed["resume"]
    cfg = A.load_config(root)
    st = load_state(root)
    if not dry_run:
        st["resume"] = dict(resume, announced=int(now))
        save_state(root, st)
    items = resume_items(root, cfg, st, resume, owed["folded"], now, told=owed.get("told") or ())
    named = [item["key"] for item in items if item["key"]]
    audience = "human" if any(item["audience"] == "human" for item in items) else "architect"
    if audience == "architect" and named:
        if not architect_hold_reason(root, cfg, A.metered_adapter(cfg), st, now=now)["holdable"]:
            audience = "human"
    project = A.project_key(root)
    silence = float(resume["at"]) - float(resume["since"])
    title = f"{project}: watchdog resumed after {_span(silence)}"
    lines = [f"{len(named)} stand: {', '.join(named)}" if named else "nothing stands",
             f"nothing ran from {_when(resume['since'])} to {_when(resume['at'])}; each clock restarts now"]
    lines += [f"- {item['key'] or 'this cycle'}: {'; '.join(item['lines'])}" for item in items]
    lines.append("polyctl alarms, polyctl notices and polyctl status show more")
    msg = "\n".join(lines)
    _FACTS["resume"] = {"silence_s": int(silence), "audience": audience, "named": named}
    if dry_run:
        _note_above_verdict(f"DRY RUN: would send one resume notice to the {audience} naming {len(named)} "
                            f"condition(s){': ' + ', '.join(named) if named else ''}")
        return None
    st["resume"].update(audience=audience, named=named)
    save_state(root, st)
    if not named:
        A.record_notice(root, title, msg, sent=False, key="resume")
    elif audience == "human":
        shown = _ring(title, lines[0].replace('"', "'")[:200], cfg,
                      f"*{_markdown_plain(title)}*\n{_markdown_plain(msg)}", root)
        A.record_notice(root, title, msg if shown else f"{msg}\n[no channel showed it]", sent=shown, key="resume", named=named)
        for item in items if shown else ():
            if item["key"]:
                A.alarm_rang(project, item["key"], now, what=item.get("what"))   # it rang once, for what it said
            if item["key"] and item["red"]:
                A.alarm_named(project, item["key"], now)
    else:
        A.record_notice(root, title, msg, sent=False, key="resume", named=named)
        A.write_report(root, cfg, "resumed", lines,
                       key=time.strftime("%Y%m%d-%H%M", time.localtime(float(resume["at"]))))
    _note_above_verdict(f"resumed after {_span(silence)}: one notice to the {audience} names "
                        f"{len(named)} condition(s)")
    return audience


def ring_unseen_requests(root, cfg, st, restart, told=()):
    """Ring each decision request nobody has been shown by its age, unless an alarm to a person tells it (#30).

    The architect is told first, then a person's desktop and phone, then e-mail. One written
    before a resume waits from the resume: nobody could have acted in the time nothing ran
    (RESUME-QUIET).

    A request an alarm to a person tells this cycle - a "needs you" no architect will act
    on, `reports-no-wake` or `present-pending` - is one condition, on that alarm's ladder.
    Rehearsing the catch-up planned for 2026-10-01, a request nobody had been shown and no
    architect could act on was mailed eight times in a day, four under its anomaly's key and
    four under its own. Once no such alarm tells it, as when an architect can act on it again,
    its own ladder counts from the last cycle one did, as it counts from a resume: a request a
    person has been told of for hours does not ring red the moment an architect may read it.
    A resume notice names such a request under that alarm alone (CATCHUP-POLISH).
    """
    project = A.project_key(root)
    now = time.time()
    was = st.get("unseen_told") if isinstance(st.get("unseen_told"), dict) else {}
    kept = {}
    resuming = _RESUME.get()
    if resuming is not None:
        resuming["told"] = sorted(told)
    for message in A.unseen_messages(root, cfg):
        if message["class"] != "needs-decision":
            continue
        if message["id"] in told:
            kept[message["id"]] = int(now)
            continue
        if message["id"] in was:
            kept[message["id"]] = was[message["id"]]
        since = max(restart, float(kept.get(message["id"]) or 0))
        carried = message["at"] < since
        minutes = (max(0.0, now - since) if carried else message["age"]) / 60
        level = ("red" if minutes >= S.get(cfg, "mail.unseen_red_minutes")
                 else "orange" if minutes >= S.get(cfg, "mail.unseen_orange_minutes")
                 else "yellow" if minutes >= S.get(cfg, "mail.unseen_yellow_minutes") else None)
        if level:
            reason = "the watchdog resumed" if since == restart else "an alarm to a person last named it"
            text = f"{message['id']} has waited {int(message['age'] / 60)}m and nobody has been shown it" \
                + (f" ({int(minutes)}m since {reason})" if carried else "")
            # It rings as it crosses a threshold, and its red is the red threshold: rung every hour between
            # them, one unseen request reached the desktop and the phone 15 times in a day, and an hour of
            # orange mailed it two hours before its red (NOISE-REPEATS).
            notify(f"{project}: unread decision request", text, root, key=f"unseen:{message['id']}", window=3600,
                   audience="architect" if level == "yellow" else "human",
                   level=None if level == "yellow" else level, what=level,
                   red_after=S.get(cfg, "mail.unseen_red_minutes") * 60)
    if kept != was:
        st["unseen_told"] = kept
        save_state(root, st)


def _pr_watch_last_path(root):
    """The sidecar that says when a cycle last attempted to read pull requests. Not the mail record."""
    return os.path.join(root, ".polyctl", "pr-watch.last")


def _pr_watch_attempt_at(path):
    """When the last attempt was, or None when the sidecar is absent.

    The file holds that instant as one integer and as its mtime. Aging either one — rewriting the
    integer, or moving the mtime — is enough: the earlier of the two is the attempt.
    """
    try:
        when = os.path.getmtime(path)
    except OSError:
        return None
    try:
        with open(path, encoding=UTF8) as fh:
            recorded = int(fh.read().strip())
    except (OSError, ValueError):
        return when
    return min(when, float(recorded))


def _record_pr_watch_attempt(path):
    """The attempt stands from now, as one integer and as the file's mtime."""
    now = time.time()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding=UTF8) as fh:
        fh.write(f"{int(now)}\n")
    os.utime(path, (now, now))


def _alarm_pr_watch(root, exc):
    """One alarm to a person that this cycle could not read pull requests. A channel that fails stays here."""
    text = " ".join(str(exc).split()) or type(exc).__name__
    try:
        notify(f"{A.project_key(root)}: pull requests could not be read", text, root,
               key="pr-watch-unreadable", window=6 * 3600, audience="human")
    except Exception as told:
        print(f"the pull-request alarm could not be raised ({type(told).__name__})")


def run_pr_watch(root, cfg, dry_run):
    """One read of this checkout's pull requests on a watchdog cycle, when pr.watch is on.

    gh is the one `pr_watch` already runs, bounded by the timeout those calls already have. A dry
    cycle, and a project with pr.watch off, asks nothing and writes no `.polyctl/pr-watch.last`.
    A cycle skips the read while the last attempt is under `pr.watch_minutes` old. The attempt is
    recorded after it, a failure included, so a gh that cannot answer is not asked every cycle.
    Any failure raises one alarm to a person and never ends the cycle. A pass that reads says nothing more.
    """
    if dry_run:
        return
    path = _pr_watch_last_path(root)
    attempted = False
    try:
        if S.get(cfg, "pr.watch") != "on":
            return
        last = _pr_watch_attempt_at(path)
        if last is not None and time.time() - last < S.get(cfg, "pr.watch_minutes") * 60:
            return
        attempted = True
        gh = A.runnable_binary("gh")
        if not gh:
            raise OSError("gh is not on this machine (PATH, binaries.extra_dirs, the usual install "
                          "directories): polyctl reads pull requests only through GitHub's CLI. Install it and "
                          "run `gh auth login`; nothing was mailed")
        A.pr_watch(root, cfg, gh)
    except Exception as exc:
        _alarm_pr_watch(root, exc)
    if attempted:
        try:
            _record_pr_watch_attempt(path)
        except OSError:
            pass


# ---- one turn of the implementer: composed, checked and started in one place (RUN-COMMAND) -----
#
# The watchdog's nudge and `polyctl run` start the same turn: the shipped adapter's command, its grant for a
# turn nobody attends, its checks and its record. Only what the turn is told, and when one may start, differ.


def round_budget_state(root, cfg):
    """(rounds, budget, whether the architect re-specified the slice since its newest review)."""
    budget = S.get(cfg, "round_budget")
    revs = A.reviews(root, cfg["reviews"], limit=1)
    intervened = False
    if revs:
        # Only the architect re-specifies a slice; any other mail, the watchdog's own
        # included, is not an intervention (audit). Files can be acknowledged while
        # this reads them.
        try:
            rev_mt = os.path.getmtime(os.path.join(root, cfg["reviews"], revs[0][0]))
        except OSError:
            rev_mt = time.time()
        for m in A.mailbox(root, cfg["mailbox"]):
            if not A.from_architect(m, cfg):
                continue
            try:
                newer = os.path.getmtime(os.path.join(root, cfg["mailbox"], m)) > rev_mt
            except OSError:
                continue
            if newer:
                intervened = True
                break
    return A.rounds(root, cfg["reviews"]), budget, intervened


def implementer_turn(root, cfg, prompt, model=None, effort=None, fresh=False, off_argv=False):
    """(the implementer's command as it would start, None), or (None, (code, why)) when it cannot be composed.

    `model` and `effort` stand in for the implementer block's, for this turn alone; one its adapter has no flag for,
    or an effort it does not list, stops the turn (`option`), where the block's own is left out as before. With
    `fresh`, an implementer that has no session yet, or whose adapter declares no session store polyctl reads, starts
    one with the adapter's `send` under the grant its resume carries; a session polyctl cannot tell for the
    implementer's is never passed over so (SESSION-IDENTITY). With `off_argv` the prompt goes on standard input
    where the adapter takes one: it carries a caller's words. Nothing is started, written or told here.
    """
    impl = cfg.get("implementer") or {}
    # Past what one argument carries, the prompt goes on standard input where the implementer's
    # adapter declares it may; a detached turn takes no file polyctl would remove after it (PROMPT-CHANNEL).
    # A batch program on Windows takes it there whatever its size, and one whose adapter declares no
    # standard input is not started: prompt_input decides once argv[0] is resolved (WINDOWS-CMD-CHANNEL).
    # A grant the resume carries of its own admits what a command rewriter makes of each command it
    # names, as the one options.unattended appends does (GRANTS-RTK). The turn is composed from the
    # adapter the package ships, never from the user's or the project's layer, which an agent can
    # write (TURN-ARGV).
    shipped = A.turn_adapter(impl.get("adapter"))
    if shipped is None:
        return None, ("adapter", A.turn_refusal("implementer", impl.get("adapter"), []))
    # Only a session that is the implementer's is resumed: pinned, recorded, or found where no other
    # role's sessions are kept beside it. One read beside a role that is not settled is not (SESSION-IDENTITY).
    sess, withheld = A.session_to_resume(cfg, "implementer")
    first = bool(fresh and not sess and A.may_start_session(cfg, "implementer"))
    template = A.first_turn_argv(shipped) if first else (shipped.get("resume") or {}).get("argv") or []
    plan, refused = A.prompt_plan(A.admit_rewrites(template)[0], prompt, impl.get("adapter"), detached=True,
                                   off_argv=off_argv)
    if refused:
        return None, ("prompt", refused)
    if not sess and not first:
        return None, ("session", withheld)
    argv = [x.replace("{session}", sess or "").replace("{prompt}", prompt) for x in plan["argv"]]
    if not argv:
        return None, ("command", "adapter has no resume command")

    # Resolve the CLI and hand the child a usable PATH — see child_path(). Never a program the current
    # directory holds, which Windows looks in before PATH (WINDOWS-NO-CWD-EXEC), nor one inside the tree (ROUTE-ARGV).
    search = child_path()
    resolved = A.program_path(argv[0], path=A.outside_repository(search, root))
    if not resolved:
        return None, ("binary", (argv[0], search))
    named, argv[0] = argv[0], resolved
    # What a turn nobody attends starts with: the grant its adapter declares for one, or its
    # trust_all, and only when the resume carries no allowlist of its own - appending
    # --dangerously-skip-permissions on top of --allowedTools would silently override the
    # narrower grant. A flag that turns off the harness's own sandbox waits for a person, and the
    # permission mode is the one the adapter pins, whatever a person's settings default to (GRANTS-PINNED).
    added, added_why = A.unattended_flags(shipped, argv)
    bypass = A.bypass_refusal(shipped, added, cfg)
    if bypass:
        return None, ("bypass", bypass)
    argv += added
    argv, pinned = A.pinned_argv(argv, "implementer")
    if pinned:
        added = added + pinned
        added_why = "; ".join(filter(None, [added_why, "the implementer's command names no permission mode, "
                                                       "so polyctl appends the one its adapter pins"]))
    # The project chooses the implementer's model and effort in its config; the
    # adapter says how to spell them. Nothing is appended for an adapter that
    # has no such option, or declares it null: one with no flag for it (TURN-ARGV).
    opts = shipped.get("options") or {}
    values = {}
    for key, asked in (("model", model), ("effort", effort)):
        val = values[key] = asked or impl.get(key)
        listed = opts.get("effort_values") if key == "effort" else None
        if asked and not isinstance(opts.get(key), list):
            return None, ("option", f"{impl.get('adapter')} has no flag for a turn's {key}, so --{key} cannot be honoured")
        if asked and listed and val not in listed:
            return None, ("option", f"{impl.get('adapter')} takes no effort {val!r}: it takes {', '.join(listed)}")
        if val and isinstance(opts.get(key), list) and not any(str(a).startswith(f"--{key}") for a in argv):
            if listed and val not in listed:
                print(f"effort {val!r} not in {listed}; ignored")
                continue
            argv += [x.replace("{" + key + "}", str(val)) for x in opts[key]]
    return {"argv": argv, "named": named, "plan": plan, "prompt": prompt, "session": sess, "search": search,
            "added": added, "why": added_why, "model": values["model"], "effort": values["effort"],
            "first": first}, None


def turn_stopped_now(root, cfg, adapter, st, idle_seconds, running=False):
    """Why a turn someone asks for may not start in this tree now: (code, why), or None (RUN-COMMAND).

    The guards of the cycle that hold for any turn, whoever asks for it, in the cycle's order; it reads and starts,
    reaps, parks and rings nothing. `later` is a state that passes - a hold, a turn at work, a spent window - and
    `refused` one that a person or the architect ends. What makes a nudge useless - nothing to continue, an open
    question, a backoff - does not stop a turn that brings its own work. `running` says the turn continues a slice
    under `running`, whose round budget is then asked too.
    """
    held = A.hold_state(root)
    if held:
        return "later", f"held by {held.get('by')} for {held.get('minutes')}m: {held.get('reason', '')}"
    try:
        _FACTS.pop("slice_budget", None)
        with contextlib.redirect_stdout(io.StringIO()):       # its dry words are a cycle's, not this command's
            over = slice_budget(root, cfg, dry_run=True)
        if over:
            read = (_FACTS.get("slice_budget") or {}).get("readings") or {}
            said = "; ".join(f"{item}: {reading}" for item, reading in read.items())
            return "refused", ("a running slice is past the budget it was given, or a reading its budget needs is missing"
                               + (f" ({said})" if said else ""))
        # A turn in this tree, a person's session among them; an agent nobody can place may be one (#71).
        gone = set(A.orphans(root, adapter))
        writers = [pid for pid in A.agent_pids(root, adapter) if pid not in gone]
        if writers or child_alive(st):
            return "later", (f"{len(A.process_trees(writers)) if writers else 1} agent turn(s) already in this tree"
                             + (f" ({', '.join(str(pid) for pid in writers[:6])})" if writers else ""))
        unplaced = A.unplaced_agent_pids(root, adapter)
        if unplaced:
            return "later", f"{len(unplaced)} agent process(es) cannot be placed in a tree, and one may be this tree's"
    except TableUnreadable as exc:
        return "later", str(exc)
    msgs, _ = A.session_paths(cfg)
    if msgs and os.path.exists(msgs):
        # No process of it is here, and the session may still be at work where this machine cannot see it.
        wrote = A.last_write(msgs, A.transcript_shape(adapter))
        ours = wrote <= float(st.get("turn_exit_at") or 0) + 2      # its last turn was polyctl's, and polyctl saw it end
        if time.time() - wrote < idle_seconds and not ours and not A.turn_ended(cfg):
            return "later", f"the implementer's session wrote {int(time.time() - wrote)}s ago and has not ended its turn"
    elsewhere = A.working_elsewhere(cfg, idle_seconds)
    if elsewhere:
        return "later", f"the implementer is working in {elsewhere['name']}"
    now, park = time.time(), st.get("quota_park") if isinstance(st.get("quota_park"), dict) else None
    until = float((park or {}).get("until") or 0)
    stop = usage_limit_stop(cfg, st, adapter)
    if stop and stop["at"] > float(st.get("quota_resumed") or 0):
        until = max(until, quota_park_for(stop, [], now, S.get(cfg, "watchdog.quota_retry_hours") * 3600)["until"])
    if until > now:
        return "later", f"the implementer stopped on its usage limit; not before {_when(until)}"
    if not quota_ok(A.metered_adapter(cfg)):
        return "later", "the implementer's provider has no headroom left"
    degraded = provider_degraded(root)
    if degraded:
        return "later", f"the provider is degraded ({degraded})"
    if running:
        rounds, budget, respecified = round_budget_state(root, cfg)
        if rounds > budget and not respecified:
            return "refused", (f"the slice is over its round budget ({rounds}/{budget}): the architect re-specifies it, "
                               "splits it or gives it to another actor")
    unseen = harness_config_hold(root) or turn_hold(root, cfg, "implementer")
    return ("refused", unseen) if unseen else None


def implementer_turn_refusal(root, cfg, turn):
    """Why a composed implementer turn may not start as it stands, or None (TURN-ARGV)."""
    return A.turn_refusal("implementer", (cfg.get("implementer") or {}).get("adapter"), [turn["named"]] + turn["argv"][1:],
                          root=root, resolved=turn["argv"][0], search=turn["search"],
                          values={"session": turn["session"], "model": turn["model"], "effort": turn["effort"]},
                          prompt=turn["prompt"])


def start_implementer_turn(root, cfg, st, turn, size, kind="nudge", data=None):
    """Start a composed turn and wait out its first seconds: ({"proc", "exit", "log", "at"}, None) or (None, (code, why)).

    `exit` is None for a turn that outlived them. The turn, its process and what the work looked like before it are in
    the watchdog's state `st`, saved here, whoever asked for it: the next cycle knows the turn as its own.
    """
    # Never discard the child's output. A nudge that dies on an expired login or
    # an exhausted plan looks exactly like an agent that ignored us, and the
    # difference is the only thing worth knowing at that moment.
    key = A.project_key(root)
    log_path = os.path.join(STATE_DIR, A.project_file_name("nudge-log", key))
    os.makedirs(STATE_DIR, exist_ok=True)
    env = dict(os.environ, PATH=turn["search"], POLYCTL_ROLE="implementer")
    added = turn["added"]
    if not record_turn_flags(root, "implementer", added, turn["why"]):
        return None, ("flags", "the flags added to the implementer's command could not be recorded")
    held = A.hold_state(root)
    if held:
        return None, ("held", held.get("by"))
    given, refused = A.prompt_input(turn["plan"], root, turn["argv"])
    if refused:
        return None, ("prompt", refused)
    # A child can finish its useful work inside the startup wait (TRIAGE-2-MEDIUM).
    nudged_fp = A.work_fingerprint(root)
    nudged_inputs = A.nudge_inputs(root, cfg)
    with open(log_path, "a", encoding=UTF8) as log:
        # A run's header is a nudge's: what reads this log finds the last turn by it.
        log.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} nudge"
                  f"{' (added: ' + ' '.join(added) + ')' if added else ''} ===\n")
        log.flush()
        try:
            proc = subprocess.Popen(given["argv"], cwd=root, env=env,
                                    stdin=subprocess.DEVNULL if given["stdin"] is None else given["stdin"],
                                    stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True)
        finally:
            A.release_prompt(given)
    # The turn is on record before its first seconds are waited out: a cycle cut off in them left a turn
    # running in a session of its own that no state named, and the next cycle cut the log it still wrote
    # (JOURNAL-3-3).
    try:
        child_start = A._process_start(proc.pid, refresh=True)
    except Exception:
        child_start = None
    began = time.time()
    st.update(child_pid=proc.pid, child_start=child_start, last_nudge=began)
    save_state(root, st)

    # Give it a moment to fail. A healthy turn runs for minutes; anything that
    # exits within seconds died rather than started.
    early = None
    for _ in range(12):
        time.sleep(1)
        if proc.poll() is not None:
            early = proc.returncode
            break

    # A turn someone asked for is no nudge the agent ignored: the backoff counts from it.
    st.update(attempts=st.get("attempts", 0) + 1 if kind == "nudge" else 0, last_nudge=time.time(),
              last_size=size, child_pid=proc.pid, child_start=child_start,
              last_fingerprint=nudged_fp,
              nudge_size=size, nudge_fingerprint=nudged_fp,
              nudge_inputs=nudged_inputs)
    # Told once its first seconds are over, with the exit of a turn that did not outlive them (EVENTS-LOG).
    A.emit_event(root, kind, dict(data or {"attempt": st["attempts"]}, pid=proc.pid, exit=early))
    return {"proc": proc, "exit": early, "log": log_path, "at": began}, None


def turn_failed(st, log_path, code):
    """Put a turn that ended with `code` on the state as the last error; the end of what it wrote, redacted."""
    tail = ""
    try:
        with open(log_path, encoding=UTF8) as fh:
            tail = A.redact(" ".join(fh.read().strip().split("\n")[-3:])[-300:])
    except OSError:
        pass
    st.pop("child_pid", None)                 # it is gone; do not guard on a dead pid
    st["last_error"] = {"at": time.time(), "code": code, "tail": tail}
    return tail


def _cycle_impl(args, root):
    # The silence this cycle ends is read before its own heartbeat overwrites it.
    silence = A.heartbeat_age(root)
    # Proof the watchdog ran, before anything that can end the cycle early: a
    # broken session binding was reported to people as a dead watchdog (audit).
    if not args.dry_run:
        A.heartbeat(root)
    cfg = A.load_config(root)
    # Which session the implementer holds, before anything can end the cycle: a spend budget reads each one a run
    # had, and a budget set later in the run needs those before it (FAB-851).
    if not args.dry_run:
        try:
            A.note_held_session(root, cfg)
        except Exception as exc:
            print(f"the implementer's session was not recorded ({type(exc).__name__}: {exc})")
    # After a long silence this cycle is a resume: what stands is named once, in one notice
    # sent as the cycle ends, and what the silence carried ages from now (RESUME-QUIET).
    resume = resume_after(root, cfg, silence, dry_run=args.dry_run)
    restart = float((resume or {}).get("at") or 0)
    if resume and not resume.get("announced") \
            and time.time() - restart <= S.get(cfg, "watchdog.resume_gap_hours") * 3600:
        _RESUME.set({"resume": resume, "folded": []})
        if not args.dry_run:
            # Nothing watched these episodes: they close unannounced and the notice names them.
            A.expire_alarms(A.project_key(root), quiet_for=resume.get("quiet") or A._alarm_reset_after())
        print(f"resume: no watchdog cycle for {_span(restart - float(resume['since']))} before this one; what "
              "stands is named in one notice when this cycle ends, and its clocks restart")
    # A person's blocker stands even with no implementer or transcript (TRIAGE-2-MEDIUM).
    project = A.project_key(root)
    # What the implementer declares needs a person reaches a person, never held for an agent (#92).
    for item in A.human_waits(root):
        needs = item["notes"].get("needs") or item["title"]
        notify(f"{project}: needs you", f"{item['id']} waits on a person: {needs}", root,
               key=f"waiting-human:{item['id']}", window=6 * 3600, audience="human", what=needs)
    # Before anything that can end the cycle: a commit made around the hook was not measured in a cycle that
    # ended for want of an implementer block or a transcript, and an agent can take either away (the review of
    # ATTACK-SUITE, LEDGER-HISTORY).
    if not args.dry_run:
        landed = report_ungranted_commits(root, A.project_key(root))
        _FACTS["ungranted_commits"] = landed[:120] if landed else None
        # Opt-in, and before a missing transcript can end the cycle: GitHub is not the session.
        run_pr_watch(root, cfg, args.dry_run)
    impl = cfg.get("implementer") or {}
    if not impl:
        if not A.hold_state(root) and slice_budget(root, cfg, dry_run=args.dry_run):
            return 0
        print("no implementer session; nothing to watch")
        return 0
    adapter = A.load_adapter(impl.get("adapter", ""), root)
    # The quota gates read the quota by the command the package's adapter declares: reading it runs that command,
    # and the project's layer is a file the implementer writes (TRIAGE-HIGHS).
    metered = A.metered_adapter(cfg)
    msgs, _ = A.session_paths(cfg)
    if not msgs or not os.path.exists(msgs):
        if not A.hold_state(root) and slice_budget(root, cfg, dry_run=args.dry_run):
            return 0
        # An `auto` polyctl could not resolve says why, where it read as a transcript gone missing (SESSION-IDENTITY).
        state = A.session_state(cfg, "implementer") or {}
        print(f"the implementer's session is {state['how']}: {state['why']}; nothing to watch"
              if not state.get("session") and state.get("why") else "no transcript; nothing to watch")
        # A slice parked on its session's limit waits for that session: with its transcript gone - a harness
        # deletes old ones - nothing can resume it, and the cycle ended here before the park's alarm, so it
        # waited on unseen (JOURNAL-6). The alarm stands and says why.
        st = load_state(root)
        park = st.get("quota_park") if isinstance(st.get("quota_park"), dict) else None
        if park and park.get("items") and not args.dry_run:
            touch_quota_park(root, st, cfg)
            notify(f"{A.project_key(root)}: a parked slice cannot resume",
                   f"{', '.join(park['items'])} waits for the implementer's session, and its transcript is gone, so "
                   "nothing resumes it when the limit resets - pin a session the store still holds, or move the "
                   "slice on by hand", root, key="park-transcript-gone", window=6 * 3600, audience="human")
        return 0

    # The implementer's silence ends at its last write, a subagent's included: a session whose transcript is
    # quiet while its subagent works is not idle, and its lingering runtime is not hung.
    age = time.time() - A.last_write(msgs, A.transcript_shape(adapter))
    size = os.path.getsize(msgs)
    st = load_state(root)
    if not args.dry_run:
        _adopt_started_steps(root)        # before anything counts writers or decides a wake
        A.reconcile_mail_ledger(root, cfg)  # deleted mail becomes a consumed row
        A.record_progress(root, cfg)      # history of what moved, for the spin check
        _close_deferred_done(root, st)
    project = A.project_key(root)
    try:
        bd = A.board(root)
        _FACTS.update(idle_s=int(age), transcript_bytes=size,
                      inbox=len(A.implementer_inbox(root, cfg)),
                      standing_request=bool(A.waiting_on_architect(root, cfg)),
                      queued=len(bd["queued"]), running=len(bd["running"]), blocked=len(bd["blocked"]),
                      hold=bool(A.hold_state(root)),
                      arch_quota_until=st.get("arch_quota_until") or None,
                      arch_present=A.architect_present(root, cfg.get("architect") or {}),
                      last_wake_error=(st.get("wake_error") or {}).get("kind"))
    except Exception as exc:                                  # facts must never stop a cycle
        _FACTS["facts_error"] = str(exc)[:120]
    # Alarm hygiene, every cycle: keep durable conditions raised before closing
    # episodes that went quiet, then say so once.  A quota window lives in state,
    # so unlike a transient notice it must keep aging toward red while it stands.
    # In dry-run, notify previews that same touch without persisting it.
    # A present, working architect is not at quota, whatever the cache says (#40).
    architect = cfg.get("architect") or {}
    try:
        present = st.get("arch_quota_until", 0) > time.time() and architect.get("argv") \
            and A.architect_present(root, architect)
    except TableUnreadable as exc:
        # Presence that was not measured clears nothing; the guards below stand down on the same table
        # once they ask it, after the alarms and the ping this cycle owes (WINDOWS-TABLE-CLOSED).
        present = False
        print(f"{exc}; the architect's cached quota block stands")
    if present:
        st.pop("arch_quota_until", None)
        save_state(root, st)
        print("the architect is present and working; its cached quota block is cleared")
    touch_architect_quota(root, st, cfg)
    touch_quota_park(root, st, cfg)
    if not args.dry_run:
        for e in A.expire_alarms(project):
            _announce_resolved(root, e)
        # The dead man's switch is a real external ping, not an explain probe.
        _FACTS["ping"] = A.ping(root)
    else:
        _FACTS["ping"] = "dry-run"
    if not args.dry_run:
        _sample_credits(root, st, A.implementer_adapter_id(cfg), project)
        _schedule_hunt(root, cfg, st)
    _schedule_catchup(root, cfg, st)
    # Only meaningful when no implementer turn is running: a sub-agent's writes
    # do not appear as the parent's tool calls and would read as a stranger's.
    # Whose they are cannot be told where the process table cannot be read, and
    # the writer guard below stands down on it (WINDOWS-TABLE-CLOSED).
    try:
        fe = [] if A.agent_pids(root, adapter) else A.foreign_edits(root, cfg)
    except TableUnreadable as exc:
        fe = []
        _FACTS["process_table"] = str(exc)
    _FACTS["foreign_edits"] = fe
    _FACTS["decisions_ringing"] = escalate_open_decisions(root, project, dry_run=args.dry_run, since=restart)
    parked = A.reviewer_state(root)
    if parked.get("pending_review") and not parked.get("until") and not args.dry_run:
        notify(f"{project}: a review is parked",
               f"the reviewer was unavailable: {A.redact(parked.get('reason') or '?')[:120]} — a person "
               "restores it, carries the request with polyctl collect-review, or waives", root,
               key="review-parked", window=24 * 3600, audience="human")
    for sib, age_s in A.stale_siblings(root).items():
        # Right after a resume every sibling looks as silent as this watchdog was, until its
        # own next cycle: a sibling's silence counts from the resume too (RESUME-QUIET).
        if time.time() - restart <= 15 * 60:
            continue
        notify(f"{sib}: watchdog silent", f"no heartbeat for {age_s // 60}m — its watchdog is not "
               f"running; {A.scheduler_hint()} / polyctl watchdog status", root, key=f"watchdog-dead:{sib}",
               window=3600, audience="human")
    hs = A.hold_state(root)
    # A hold carried over a silence stands from the resume (RESUME-QUIET).
    if hs and time.time() - max(int(hs.get("at") or time.time()), restart) > 4 * 3600:
        notify(f"{project}: hold standing {int((time.time() - hs['at']) / 3600)}h",
               f"set by {hs.get('by', '?')}: {hs.get('reason', '')} — polyctl hold release when done",
               root, key="hold-standing", window=6 * 3600, audience="human", level="red")

    # Harness configuration an agent changed here reaches a person, held or not: a person who starts a session in
    # this tree runs it too (HARNESS-CONFIG).
    tell_harness_config(root, project)
    # An agent that is busy and producing nothing never trips the idle guard, so
    # check it before the guard chain rather than inside it. Notify only; a nudge
    # would add a turn to a loop that is already spending them.
    spin = A.spinning(root)
    if spin and time.time() - st.get("last_spin_notice", 0) > 1800:
        notify(f"{project}: agent spinning", f"{spin}m busy, nothing committed or changed — needs re-specifying", root, audience="architect")
        st["last_spin_notice"] = time.time()
        save_state(root, st)
        print(f"spinning: {spin}m active with no artifact change")

    # -1 — a human has taken the tree. Nothing else in this chain may override it.
    held = A.hold_state(root)
    if held:
        # Nothing below runs, so no other alarm tells a request nobody has been shown (#30).
        ring_unseen_requests(root, cfg, st, restart)
        print(f"held by {held.get('by')} for {held['minutes']}m: {held.get('reason','')}")
        return 0

    # -1b — a running slice past its budget, or whose budget reading is missing, parks here and
    # nothing after this runs for it (SLICE-BUDGET).
    if slice_budget(root, cfg, dry_run=args.dry_run):
        return 0

    # Report anything needing judgement before the guard chain stands down on it.
    # Standing down silently is how a condition persists for hours: the watchdog
    # was right to not act and wrong to be the only one who knew.
    told = set()
    escalate(root, cfg, adapter, age, args, st, told=told)
    # A request nobody has been shown climbs its own ladder only where no alarm to a person
    # already tells it (#30, CATCHUP-POLISH).
    ring_unseen_requests(root, cfg, st, restart, told)

    # 0 — is ANY agent already working this tree? Not just the child we started.
    #
    # Tracking only our own last child was wrong, and expensively so: every nudge
    # spawns a detached process, nothing reaps them, and this project accumulated
    # fifteen live agent processes in one repository with four still burning CPU.
    # Each was invisible to a guard that remembered a single pid. Ask the OS which
    # processes have this repo as their cwd, and treat any of them as a writer.
    # What an ended turn left behind is cleared before anything is counted. A
    # wrapper that was reaped by pid — or exited on its own — leaves its runtime
    # and engine children alive with this repo as their cwd; the implementer
    # counts them as writers and refuses to write, its empty turns trip the
    # reaper again, and the reaper makes one more. They are identified by shape
    # (no terminal, dead group leader), never by age, so nothing a person is in
    # can match.
    dead = A.orphans(root, adapter)
    if dead:
        print(f"{len(dead)} orphaned agent process(es) left by an ended turn; clearing {dead}")
        if not args.dry_run:
            A.record_notice(root, "orphans cleared", f"{len(dead)} leftover process(es): {dead}", False, key="orphans")
            left = A.sweep_orphans(dead)
            if left:
                # Said, not assumed cleared: a remnant the sweep could not stop is swept again next cycle
                # (WINDOWS-STOP-PROVEN).
                print(f"{len(left)} leftover process(es) still run after the sweep: {left}")
    running = [p for p in A.agent_pids(root, adapter) if p not in set(dead)]
    # Windows has no process groups to find an ended turn's leftovers by: none looked for is not none, and what
    # `running` holds may be such leftovers (WINDOWS-SAY-WHY).
    _FACTS.update(writers=len(A.process_trees(running)) if running else 0,
                  orphans=None if os.name == "nt" else len(dead))
    # An agent whose working directory Windows would not let polyctl read cannot be placed (#71,
    # WINDOWS-CWD-2). One that cannot be placed may be this tree's writer; starting another
    # beside it is the two-writer incident, so stand down and say why.
    unplaced = A.unplaced_agent_pids(root, adapter)
    if unplaced:
        print(f"{len(unplaced)} agent process(es) cannot be placed in a tree - their working directory "
              f"could not be read ({unplaced}); not starting another turn")
        return 0
    if running:
        # A process being alive is not a turn being in flight. An agent can finish
        # its turn and never exit, and the first version of this guard treated that
        # hung process as a writer — so one zombie blocked every future nudge for
        # seven hours while the slice it had already finished sat uncommitted.
        # Fixing an accumulation bug had quietly introduced a deadlock.
        #
        # Tell them apart by the transcript: a live turn writes to it. Silence far
        # past the idle threshold, with a process still up, is hung, not busy.
        turns = A.process_trees(running)
        # The transcript closed the turn and the process is still here past the
        # idle window: a runtime that forgot to exit, not a turn. Reap now.
        ended = A.turn_ended(cfg) and age >= args.idle_minutes * 60
        if ended:
            print(f"turn ended in the transcript {int(age / 60)}m ago but {len(running)} process(es) linger; reaping")
        if age < args.idle_minutes * 60 * 3 and not ended:
            print(f"{len(turns)} turn(s) already in this tree "
                  f"(roots {turns}, {len(running)} processes); not starting another")
            if len(turns) > 2:
                notify(f"{project}: turns piling up",
                       f"{len(turns)} concurrent turns — `polyctl hold` to clear", root)
            return 0
        # Reaping is an action, so it keeps the conservative bound even though
        # reporting no longer does.
        print(f"{len(running)} process(es) alive but silent {int(age / 60)}m; reaping")
        notify(f"{project}: reaping hung turn",
               f"{len(running)} process(es) silent {int(age / 60)}m — cleaning up", root, audience="architect")
        if args.dry_run:
            print("DRY RUN: would reap", running)
            return 0
        # Reap only what we could have started. A person's interactive session
        # in this tree is silent between their keystrokes, not hung.
        # By process group: the flag is on the wrapper, the children carry none.
        for pid in A.agent_pids(root, adapter, headless_only=True):
            A.kill_turn(pid, signal.SIGTERM)
        for _ in range(20):
            if not A.agent_pids(root, adapter, headless_only=True):
                break
            time.sleep(0.5)
        for pid in A.agent_pids(root, adapter, headless_only=True):
            A.kill_turn(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        # Only headless turns were reaped. A person's interactive session in this
        # tree is still here and still a writer; nudging next to it starts a second.
        # Counted as what the reaper could not have started, from the same scan.
        headless = set(A.agent_pids(root, adapter, headless_only=True))
        if headless:
            # A turn the reaper could not stop - taskkill refused, a child its parent no longer names - is
            # still this tree's writer: the reaper was taken at its word and a nudge started beside it
            # (WINDOWS-STOP-PROVEN).
            print(f"{len(headless)} unattended turn process(es) still run after reaping ({sorted(headless)}); "
                  "not starting another turn")
            notify(f"{project}: a hung turn could not be stopped",
                   f"{len(headless)} process(es) of an unattended turn still run after the reaper stopped them: "
                   f"{sorted(headless)} - stop them by hand, or `polyctl hold`; no turn starts beside them", root,
                   key="reap-survived", window=6 * 3600, audience="human", what=f"still running: {sorted(headless)}")
            return 0
        people = [pid for pid in A.agent_pids(root, adapter) if pid not in headless]
        if people:
            print(f"{len(people)} interactive agent process(es) remain in this tree after reaping; "
                  "not starting another turn")
            return 0

    # 1 — still working
    #
    # Progress is not the same as a commit. A slice whose independent review found
    # real defects is *correct* to withhold the commit while it fixes them, and to
    # a HEAD-only check that looks exactly like an agent that has stopped: three
    # nudges, no movement, stand down. It happened — two hours of a live slice sat
    # idle because the counter could not tell a careful implementer from a dead
    # one. Fingerprint everything that moves when work is happening.
    fp = A.work_fingerprint(root)
    if st.get("attempts") and fp != st.get("last_fingerprint"):
        st.update(attempts=0, last_fingerprint=fp)
        save_state(root, st)
    # An implementer that answered a nudge with nothing is not asked again until
    # something it is given, or something it produces, moves (#96).
    idle = st.get("idle_answer")
    if idle and (fp != idle.get("work") or A.nudge_inputs(root, cfg) != idle.get("inputs")):
        for key in ("idle_answer", "nudge_size", "nudge_fingerprint", "nudge_inputs"):
            st.pop(key, None)
        st["attempts"] = 0
        save_state(root, st)
        print("the board, the backlog, a decision, mail or the work moved since the "
              "implementer had nothing to do; nudges resume")
    if age < args.idle_minutes * 60:
        if st.get("attempts") and size != st.get("last_size"):
            # The transcript moving is not the work moving: a nudged turn that finds
            # nothing to do writes its answer too. Only the fingerprint above resets
            # the backoff.
            st.update(last_size=size)
            save_state(root, st)
        print(f"working ({int(age)}s since last write)")
        return 0
    # Presence is the agent's, not this tree's: writing in a secondary project is working (#22).
    elsewhere = A.working_elsewhere(cfg, args.idle_minutes * 60)
    if elsewhere:
        print(f"working in {elsewhere['name']} ({int(elsewhere['age'])}s since its last write there); "
              "not nudging here")
        return 0
    # 1b — stopped on its usage limit: the running slice is parked until the limit resets, or one retry
    # where no reset was named, and no nudge is spent on a window that is spent. When the park ends the
    # cycle goes on and resumes it (QUOTA-PARK).
    if quota_park(root, cfg, st, dry_run=args.dry_run, adapter=adapter):
        return 0

    # 2 — nothing to continue. Before standing down, ask why: an empty board can
    # mean "all done" or "the queue ran dry". Only the second one is actionable,
    # and it needs the *architect*, not the implementer — refilling means pulling
    # from a tracker and deciding what may be worked, and an implementer that
    # chooses its own scope is the one thing this tool exists to prevent.
    # An implementer that asked for a decision and got no answer is not idle; it
    # is waiting, and a nudge cannot answer it. Eighty nudged turns once produced
    # eighty copies of the same request. The wake path above has already told
    # the architect; the only useful thing here is to say so and stand down.
    waiting = A.waiting_on_architect(root, cfg)
    if waiting:
        name, at = waiting
        print(f"implementer is waiting on the architect since "
              f"{time.strftime('%H:%M', time.localtime(at))} ({name}); not nudging")
        return 0
    # An open decision cannot be answered by a nudged turn (#20), and it does not
    # stop the queue while READY work stands: its slice parks and the next starts (#84).
    asked = [d for d in A.decisions(root, "open") if d.get("asked_at")]
    passing = queue_past_a_question(root)
    if asked and not passing:
        oldest = min(asked, key=lambda d: d["asked_at"])
        print(f"decision {oldest['id']} is open since "
              f"{time.strftime('%H:%M', time.localtime(oldest['asked_at']))}; not nudging")
        return 0
    if passing:
        print(f"{passing[0]} waits, and {passing[1]} is READY: an open question does not stop the queue")
    reasons = open_work(cfg, root)
    if not reasons and passing:
        reasons = [f"READY {passing[1]} while {passing[0]} waits"]
    # Nothing READY here and a secondary project has work: the nudge names it (#8).
    elsewhere_ready = None
    if not reasons and not A.ready(root):
        elsewhere_ready = A.secondary_ready(cfg)
        if elsewhere_ready:
            reasons = [f"READY {elsewhere_ready['item']} in {elsewhere_ready['name']}"]
    if not reasons:
        sc = A.sources(root)
        arch = cfg.get("architect") or {}
        depth = len(A.board(root)["queued"])
        # With a source bound, refill below its threshold; without one, an empty
        # queue is still a refill condition — the architect fills it from the
        # spec. This project had no source, so the empty queue was never a
        # refill and the only signal was the implementer's own blocked report.
        threshold = sc.get("refill_below", 3) if sc else 1
        from . import features as F
        if arch.get("argv") and depth < threshold and not F.enabled(cfg, "refill"):
            print(f"queue low ({depth}); refill feature is off — alarming instead")
            notify(f"{A.project_key(root)}: needs you", f"queue has {depth} item(s) and refill wakes are off — add slices to .polyctl/backlog.md",
                   root, key="queue-empty-no-refill", window=3600, audience="human", what="refill-off")
            return 0
        if arch.get("argv") and depth < threshold and A.architect_present(root, arch):
            print("queue low, but the architect is already at the keyboard")
            return 0
        if arch.get("argv") and depth < threshold:
            if arch_alive(root, arch):
                print("queue low, but an architect wake is already running")
                return 0
            if args.dry_run:
                # A dry refill prepares the live command too, without a version probe (ARCH-PROBE-ORDER).
                _, _, unseen = architect_command(root, cfg, arch.get("prompt", language.text(cfg, "prompt.refill")))
                unseen = unseen or harness_config_hold(root)
                print(f"queue low ({depth}); {unseen}; not waking the architect to refill" if unseen
                      else f"queue low ({depth}); would wake the architect to refill")
                return 0
            if child_alive(st):
                print("queue low, but a turn is still running")
                return 0
            if time.time() - st.get("last_refill", 0) < 1800:
                print(f"queue low ({depth}); refill wake sent "
                      f"{int((time.time() - st.get('last_refill', 0)) / 60)}m ago; waiting")
                return 0
            # A report wake may have started earlier in this same cycle, now that the
            # watchdog's own reports wake the architect (#69). The helper scan is the
            # guard; the wake's own time is the one that cannot miss a young process.
            if time.time() - st.get("last_arch_wake", 0) < 900:
                print(f"queue low ({depth}); the architect was woken "
                      f"{int((time.time() - st.get('last_arch_wake', 0)) / 60)}m ago; waiting")
                return 0
            if st.get("arch_quota_until", 0) > time.time():
                print("queue low, but the architect is at quota; waiting")
                return 0
            prompt = arch.get("prompt", language.text(cfg, "prompt.refill"))
            command, code, stopped = architect_command(root, cfg, prompt)
            if stopped:
                print(f"queue low ({depth}); {stopped}; not waking the architect to refill")
                if code == "refused":
                    tell_turn_refused(root, "architect", stopped)
                return 0
            sess, plan, pinned = command["session"], command["plan"], command["pinned"]
            argv, search, values = command["argv"], command["search"], command["values"]
            resolved, ver = A.resolve_binary(argv[0], path=command["path"])
            if not resolved:
                print(f"architect command {argv[0]} not on PATH")
                return 0
            # As in escalate(): the shipped adapter's harness, and no grant beyond its own (TURN-ARGV).
            refused = A.turn_refusal("architect", A.block_adapter(arch), argv, root=root, resolved=resolved,
                                     search=search, values=values, prompt=prompt)
            if refused:
                print(f"queue low ({depth}); {refused}; not waking the architect to refill")
                tell_turn_refused(root, "architect", refused)
                return 0
            argv[0] = resolved
            headroom = A.rotate_if_exhausted(cfg, argv, "architect")
            if not headroom["ok"]:
                print(f"queue low, but {headroom['text']}")
                return 0
            key = A.project_key(root)
            log_path = os.path.join(STATE_DIR, A.project_file_name("refill-log", key))
            if A.hold_state(root):
                print("held since this cycle began; not waking the architect to refill")
                return 0
            unseen = harness_config_hold(root) or turn_hold(root, cfg, "architect")
            if unseen:
                print(f"queue low ({depth}); {unseen}; not waking the architect to refill")
                return 0
            # A refill spends the same window a report wake does, and its failures
            # were never read (audit): check the quota and the last refill's log.
            if not quota_ok(metered):
                print("queue low, but there is no quota headroom to wake the architect")
                return 0
            failed = wake_error(log_path)
            blocked = architect_quota_until(failed, argv)
            if blocked:
                print(f"the last refill hit the architect's limit; waiting until {reset_when(blocked)}")
                return 0
            if failed and failed.get("kind") != "quota" and time.time() - (failed.get("at") or 0) < 6 * 3600:
                notify(f"{project}: refill failed", f"{failed.get('kind')}: "
                       f"{A.redact(failed.get('text', ''))[:110]}", root,
                       key="refill-failed", window=6 * 3600, audience="human")
                # A transport error is retried on the refill spacing; a binary or a
                # session that failed fails the same way until someone changes it.
                if failed.get("kind") in ("binary", "session") and failed.get("binary") == f"{resolved} {ver}":
                    print(f"the last refill with this binary failed ({failed.get('kind')}); not retrying")
                    return 0
            if not record_pinned(root, pinned):
                return 0
            given, refused = A.prompt_input(plan, root, argv)
            if refused:
                print(f"queue low, but the architect's prompt cannot be handed over: {refused}")
                return 0
            # As a wake is: claimed before its process starts (JOURNAL-2).
            step = "refill:{}:{}".format(sess or "new", int(time.time() // 3600))
            if (sess and A.session_in_use(sess, arch)) or not _claim_step(root, step):
                print("queue low, but a refill was started and is not known to have ended; waiting")
                return 0
            os.makedirs(STATE_DIR, exist_ok=True)
            with open(log_path, "a", encoding=UTF8) as log:
                log.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} refill {resolved} {ver} ===\n")
                log.flush()
                try:
                    proc = subprocess.Popen(given["argv"], cwd=root,
                                            env=dict(os.environ, PATH=search, POLYCTL_ROLE="architect"),
                                            stdin=subprocess.DEVNULL if given["stdin"] is None else given["stdin"],
                                            stdout=log, stderr=subprocess.STDOUT,   # stdin: see escalate()
                                            start_new_session=True)
                finally:
                    A.release_prompt(given)
            _record_start(root, step, proc.pid)
            st.update(arch_pid=proc.pid, last_refill=time.time())
            A.helper_register(root, proc.pid, "architect")   # a judge, not a writer
            A.acquire_architect(root, proc.pid, "watchdog refill")
            save_state(root, st)
            A.emit_event(root, "wake", {"why": "refill", "queue": depth, "pid": proc.pid})
            print(f"queue low ({depth} < {threshold}); woke the architect")
            return 0
        print("idle, but no open work — leaving it alone")
        return 0

    # 3 — over the round budget: a nudge would only buy another identical round.
    # Unless the architect has already intervened: a coordination message newer
    # than the newest review means the slice was re-specified, and the budget
    # applies to the old specification, not the new one.
    rn, budget, intervened = round_budget_state(root, cfg)
    if rn > budget and not intervened:
        notify(f"{project}: over budget", f"round {rn}/{budget} — re-specify, split or change actor", root, audience="architect")
        print(f"over budget ({rn}/{budget}); notified instead of nudging")
        return 0
    if rn > budget and intervened:
        print(f"over budget ({rn}/{budget}) but re-specified since the last review; proceeding")

    # 4 — no quota. Delivery still works: reports are written above this gate and
    # the transport is HTTP, so a pending question reaches a phone even now. What
    # stops is deciding — so hand the state to whoever can.
    if not quota_ok(metered):
        if not args.dry_run:
            if not A.recently_deferred(root, "nudge"):
                A.deferred_append(root, "nudge", reason="implementer quota")
            if time.time() - st.get("last_handoff", 0) > 3600:
                try:
                    import subprocess as _sp
                    exe = A.program_path("polyctl", path=child_path())
                    if exe:
                        _sp.run([exe, "-C", root, "handoff", "--reason",
                                 language.text(cfg, "watchdog.handoff-provider")] + _handoff_quiet(),
                                capture_output=True, timeout=120)
                        st["last_handoff"] = time.time()
                        save_state(root, st)
                except Exception:
                    pass
        notify(f"{project}: out of quota",
               "provider window exhausted; handoff note sent", root)
        print("provider out of headroom; not nudging")
        return 0

    # 4b — the provider stopped, not the agent. Nudging an outage buys nothing
    # and, while the stalled turn is still retrying, costs a second writer.
    degraded = provider_degraded(root)
    if degraded:
        notify(f"{project}: provider degraded", f"{degraded} — waiting, not nudging", root)
        print(f"provider degraded ({degraded}); waiting rather than nudging")
        return 0

    # 4c — the implementer answered the last nudge and changed nothing while nothing
    # it is given moved: it has no work it can see, whatever the board says. Asking
    # again every idle window cost 29 turns in one morning (#96). This reads what
    # the turn did, not the wording of its report.
    if (st.get("nudge_size") is not None and size > st["nudge_size"] and A.turn_ended(cfg)
            and fp == st.get("nudge_fingerprint")
            and A.nudge_inputs(root, cfg) == st.get("nudge_inputs")
            and (st.get("last_error") or {}).get("at", 0) < st.get("last_nudge", 0)):
        idle = st.get("idle_answer")
        if not idle:
            idle = {"since": st.get("last_nudge") or time.time(), "work": fp,
                    "inputs": st.get("nudge_inputs")}
            st["idle_answer"] = idle
            save_state(root, st)
            notify(f"{project}: implementer has nothing to do",
                   "it answered the last nudge without changing anything; no more nudges until "
                   "the board, the backlog, a decision or its mail changes", root,
                   key="idle-answer", window=12 * 3600, audience="human")
        since = time.strftime("%H:%M", time.localtime(idle["since"]))
        print(f"idle since {since}: the implementer answered the last nudge without changing "
              f"anything; waiting for the board, the backlog, a decision or mail; not nudging")
        return 0

    # 5 — the previous nudge changed nothing
    max_attempts = S.get(cfg, "watchdog.max_attempts")
    if st.get("attempts", 0) >= max_attempts:
        notify(f"{project}: agent stuck", f"{max_attempts} nudges, no progress — needs a human", root)
        print("backoff exhausted; notified a human")
        return 0
    if st.get("last_nudge") and size == st.get("last_size"):
        wait = args.idle_minutes * 60 * (2 ** st["attempts"])
        if time.time() - st["last_nudge"] < wait:
            print(f"backing off ({st['attempts']} attempts, waiting {int(wait)}s)")
            return 0

    # The project's own nudge, in its language, unless the cycle was handed another (LANGUAGE-PROMPTS).
    handed = getattr(args, "prompt", None)
    prompt = (language.text(cfg, "prompt.nudge") if handed is None else handed) \
        + (parked_note(cfg, *passing) if passing else "") \
        + (secondary_note(cfg, elsewhere_ready) if elsewhere_ready else "")
    if fe:
        # A person is in these files right now. Say so in the prompt; the
        # implementer keeps away from them for this turn.
        prompt += language.text(cfg, "prompt.nudge-editing", paths=", ".join(fe[:8]))
    turn, stopped = implementer_turn(root, cfg, prompt)
    if stopped:
        code, why = stopped
        if code == "adapter":
            from . import features as F
            print(f"idle {int(age)}s · {', '.join(reasons)} · {why}; not nudging")
            if F.enabled(cfg, "nudge"):
                tell_turn_refused(root, "implementer", why)
            return 0
        if code == "prompt":
            print(f"the nudge's prompt cannot be handed over: {why}; not nudging")
            return 1
        if code == "session":
            print(f"idle {int(age)}s · {', '.join(reasons)} · {why}; not nudging")
            return 0
        if code == "binary":
            notify(f"{project}: watchdog", f"{why[0]} not on PATH; cannot nudge", root)
            print(f"{why[0]} not found on PATH ({why[1]})")
            return 1
        if code == "bypass":
            notify(f"{project}: nudge refused", why, root, key="nudge-bypass-refused", window=12 * 3600,
                   audience="human", what=why)
            print(f"idle {int(age)}s · {', '.join(reasons)} · {why}; not nudging")
            return 0
        print(why)
        return 1
    argv = turn["argv"]

    from . import features as F
    if not F.enabled(cfg, "nudge"):
        print(f"idle {int(age)}s · {', '.join(reasons)} · nudge feature off; not starting a turn")
        return 0
    # The command as it starts runs the shipped adapter's harness, with no value that reads as a flag
    # and no grant beyond its own, before anything is spent on it (TURN-ARGV).
    refused = implementer_turn_refusal(root, cfg, turn)
    if refused:
        print(f"idle {int(age)}s · {', '.join(reasons)} · {refused}; not nudging")
        tell_turn_refused(root, "implementer", refused)
        return 0
    headroom = A.rotate_if_exhausted(cfg, argv, "implementer") if not args.dry_run else {"ok": True}
    if not headroom["ok"]:
        print(f"idle {int(age)}s · {', '.join(reasons)} · {headroom['text']}; not nudging")
        return 0
    # The implementer's harness runs what it wrote into its own configuration: read after the rotation, which can
    # wait minutes on keyflip, and in a dry cycle as in a live one (HARNESS-CONFIG). Its command is the one a person
    # accepted (TURN-ARGV).
    unseen = harness_config_hold(root) or turn_hold(root, cfg, "implementer")
    if unseen:
        print(f"idle {int(age)}s · {', '.join(reasons)} · {unseen}; not nudging")
        return 0
    print(f"idle {int(age)}s · {', '.join(reasons)} · nudging")
    if args.dry_run:
        print("DRY RUN:", " ".join(argv[:4]), "…")
        return 0

    started, stopped = start_implementer_turn(root, cfg, st, turn, size)
    if stopped:
        code, why = stopped
        if code == "held":
            print(f"held by {why} since this cycle began; not nudging")
        elif code == "prompt":
            print(f"the nudge's prompt cannot be handed over: {why}; not nudging")
        return 1 if code == "prompt" else 0
    early, log_path = started["exit"], started["log"]
    if early not in (None, 0):
        tail = turn_failed(st, log_path, early)
        # A nudge that died on the usage limit parks its slice now, and the park is what a person
        # is told: a park tried again at its retry would otherwise ring "nudge failed" each time (QUOTA-PARK).
        try:
            parked = quota_park(root, cfg, st, adapter=adapter)
        except Exception as exc:                  # a park that cannot be written must not take the nudge's record
            parked = False
            print(f"the park could not be written: {type(exc).__name__}: {str(exc)[:120]}")
        if not parked:
            notify(f"{project}: nudge failed", f"exit {early}: {tail[-120:] or 'see nudge log'}", root)
            print(f"nudge failed (exit {early}): {tail}")
    else:
        st.pop("last_error", None)
    save_state(root, st)
    return 0


if __name__ == "__main__":
    sys.exit(main())
