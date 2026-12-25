"""What a person can set that the code used to decide for them (#74).

Every threshold here has been wrong for some project at least once, and each time
the fix was to edit polyctl's own source. They are settings now, each with a documented
default, resolved in this module and nowhere else: the project's `.polyctl/config.json`
first, then the machine's `~/.polyctl/settings.json`, then the default below. `polyctl config`
reads and writes them and docs/configuration.md lists them; a test keeps the
registry, the documentation and the code that reads them in agreement.

A value that is present but unusable - a string where a number belongs, a number
out of range - is not used, and `polyctl doctor` says what was set and what polyctl uses.
"""
import json
import math
import os
from collections import namedtuple

UTF8 = "utf-8"    # every text file polyctl writes or reads; Windows would otherwise use cp1252

Setting = namedtuple("Setting", "default kind minimum maximum scope text")
# The longest a gate may run, in seconds: a longer wait overflowed once the machine lock was held (LEADS-GATE).
GATE_TIMEOUT_MAX = 7 * 24 * 3600


class Location(str):
    """The kind of a setting that names a repository by URL or path, so separators are allowed."""


# What becomes of a candidate nobody named an author for, where no person decided otherwise: "warn" says that its review
# is not shown to be independent and grants as before; "refuse" grants nothing on it. It warns for one release, and the
# release after that changes this one word to "refuse" (FAB-4945).
UNSTATED_AUTHOR_DEFAULT = "warn"

# scope: "project" settings are read from the project first; "machine" settings
# govern state shared by every project on the machine and are read from there only.
SETTINGS = {
    "round_budget": Setting(
        5, int, 1, None, "project",
        "review rounds a slice may spend before the watchdog stops nudging and tells a person"),
    "review.max_inflight": Setting(
        2, int, 1, None, "project",
        "submitted reviews that may run at once; a submit beyond it names what to collect"),
    "review.unhandled_minutes": Setting(
        30, int, 1, None, "project",
        "minutes a returned review may wait uncollected before the watchdog raises it"),
    "review.prune_after_days": Setting(
        30, int, 1, None, "project",
        "days after which polyctl prune moves a review artefact nothing rests on out of the repository"),
    "review_timeout": Setting(
        900, int, 1, None, "project",
        "seconds one reviewer may take; never taken from the command line"),
    "stall_minutes": Setting(
        60, int, 1, None, "project",
        "minutes a staged candidate may wait to land before throughput calls the slice stalled"),
    "slice_budget_minutes": Setting(
        0, int, 0, None, "project",
        "minutes one run of a slice may spend before the watchdog parks it; 0 leaves it unbounded"),
    "slice_budget_spend": Setting(
        0.0, float, 0, None, "project",
        "implementer spend, in the unit its adapter records, one run of a slice may reach before the "
        "watchdog parks it; 0 leaves it unbounded"),
    "size.guideline_paths": Setting(
        5, int, 1, None, "project",
        "paths a candidate may change before its boundary must say why it is one slice"),
    "size.guideline_product_lines": Setting(
        400, int, 1, None, "project",
        "product lines a candidate may change before its boundary must say why it is one slice"),
    "size.refuse_product_lines": Setting(
        4000, int, 1, None, "project",
        "product lines above which no review is credible and polyctl review refuses before spawning"),
    "size.small_overshoot_pct": Setting(
        25, int, 0, None, "project",
        "percent over the guideline small enough that verified code is never reshaped to meet it"),
    "boundary.inline_max_chars": Setting(
        400, int, 1, None, "project",
        "characters of acceptance a board row may carry before its boundary belongs in a file"),
    "merge.link_paths": Setting(
        [".venv", "node_modules"], list, None, None, "project",
        "untracked dependency directories a merge result borrows from the project to run its gates"),
    "merge.check_days": Setting(
        7, int, 1, None, "project",
        "days back polyctl doctor looks for merges no passing run of their result vouches for"),
    "evidence.max_commits_behind": Setting(
        100, int, 0, None, "project",
        "commits HEAD may move past a platform run's commit before polyctl doctor calls that platform's newest "
        "evidence stale; 0 treats any commit behind as stale"),
    "mail.unseen_yellow_minutes": Setting(
        15, int, 1, None, "project",
        "minutes a needs-decision message may wait unseen before the architect is told"),
    "mail.unseen_orange_minutes": Setting(
        60, int, 1, None, "project",
        "minutes unseen before a person's desktop and phone are told"),
    "mail.unseen_red_minutes": Setting(
        240, int, 1, None, "project",
        "minutes unseen before it rings red and goes to e-mail"),
    "retention.observation_kb": Setting(
        2048, int, 64, None, "project",
        "kilobytes an observation store (notices, progress, cycles, logs) keeps before its oldest records go"),
    "retention.evidence_keep": Setting(
        500, int, 1, None, "project",
        "newest rows a chained evidence ledger keeps live when polyctl prune --evidence seals the rest"),
    "repository.kind": Setting(
        "product", str, None, None, "project",
        "product: the architect does not implement beyond a named hotfix; tool: roles may rotate per slice"),
    "review.lenses": Setting(
        "declared", str, None, None, "project",
        "declared: lenses only where a slice names them; auto: defaults from what the candidate touches; off: none"),
    "review.stall_minutes": Setting(
        10, int, 1, None, "project",
        "minutes a reviewer may spend no CPU before it is killed as stalled, its partial answer kept"),
    "review.context_bytes": Setting(
        100_000, int, 0, None, "project",
        "bytes of commit-message claims and read-only context a review prompt may carry beside its diff, "
        "where no reviewer route holds it to one argument"),
    "review.same_family": Setting(
        "refused", str, None, None, "project",
        "refused: a reviewer of the implementer's model family is refused; labeled: another model of that "
        "family may review, labeled weaker independence, once a person opts in with --by, on the record"),
    "review.unstated_author": Setting(
        UNSTATED_AUTHOR_DEFAULT, str, None, None, "project",
        "warn: a candidate with no stated author is reviewed and granted, and every surface says that its reviewer's "
        "independence is not established; refuse: it is neither, until polyctl review --author names who wrote it; "
        "changed with --by, on the record"),
    "review.author_families": Setting(
        [], list, None, None, "project",
        "model families polyctl review --author may name besides those the adapters, roles and capability matrix declare; "
        "none: no other"),
    "mode": Setting(
        "full", str, None, None, "project",
        "full: independent reviewer and commit hooks enforced; lite: basic setup without enforcement "
        "(no reviewer probe, no commit hooks; polyctl commit refuses), switched to with polyctl mode lite --by <name>, "
        "on the record"),
    "review.transport": Setting(
        "spawn", str, None, None, "project",
        "spawn: each reviewer route runs as its command; acp: a route whose adapter's ACP command was measured to "
        "hold a reviewer to reads answers through ACP, and any other is spawned with a line saying why; a change "
        "is the reviewer's, held until a person accepts it with polyctl harness seen"),
    "hunter.every_hours": Setting(
        24, int, 1, None, "project",
        "hours between bug hunts the watchdog starts, when the hunter feature is on"),
    "hunter.files_per_run": Setting(
        8, int, 1, None, "project",
        "tracked files one hunt reads, going round the tree run by run"),
    "hunter.bytes_per_run": Setting(
        60_000, int, 1000, None, "project",
        "bytes of source one hunt reads"),
    "hunter.max_file_kb": Setting(
        512, int, 1, None, "project",
        "kilobytes of a tracked file past which no hunt reads it: a lock file, a bundle, a data set"),
    "hunter.max_leads": Setting(
        5, int, 1, None, "project",
        "new leads one hunt may send"),
    "hunter.argv": Setting(
        [], list, None, None, "project",
        "the hunter's command with {prompt}, unable to write; none: no hunt runs"),
    "hunter.id": Setting(
        "hunter", str, None, None, "project",
        "the name a hunt's runs and leads are recorded under"),
    "pr.watch": Setting(
        "off", str, None, None, "project",
        "on: polyctl pr watch --once reads this checkout's pull requests through gh and mails the implementer what "
        "needs it; off: it reads nothing"),
    "pr.watch_minutes": Setting(
        15, int, 5, None, "project",
        "minutes between reads of this checkout's pull requests on a watchdog cycle, when pr.watch is on; at least 5"),
    "mail.store": Setting(
        "deletion", str, None, None, "project",
        "deletion: handled mail is deleted; append-only: messages are kept and handling is a record"),
    "mail.sync_repo": Setting(
        None, Location, None, None, "project",
        "the one private repository the message store is pushed to as refs/mail/<project>; none: not synced"),
    "gates.default_timeout": Setting(
        600, int, 1, GATE_TIMEOUT_MAX, "project",
        "seconds a gate may run when its own definition names no timeout, at most a week"),
    "gates.coverage_min_files": Setting(
        5, int, 1, None, "project",
        "source files of one toolchain a top-level tree must hold before a gate must exercise it"),
    "watchdog.idle_minutes": Setting(
        6.0, float, 1, None, "project",
        "minutes of implementer silence before the watchdog acts"),
    "watchdog.max_attempts": Setting(
        3, int, 1, None, "project",
        "nudges without progress before a person is told the implementer is stuck"),
    "watchdog.resume_gap_hours": Setting(
        2, int, 1, None, "project",
        "hours without a watchdog cycle after which the next one is a resume: one notice names what stands "
        "and its clocks restart"),
    "watchdog.quota_retry_hours": Setting(
        5, int, 1, None, "project",
        "hours a slice parked on a usage limit that named no reset waits before one nudge tries again"),
    "decisions.human_after_minutes": Setting(
        15, int, 1, None, "project",
        "minutes an open decision waits before it rings a person"),
    "waivers.default_hours": Setting(
        24, int, 1, None, "project",
        "hours a review waiver stays open when --hours is not given"),
    "waivers.max_hours": Setting(
        168, int, 1, None, "project",
        "the longest a review waiver may be granted for"),
    "catchup.every_hours": Setting(
        0, int, 0, None, "project",
        "hours between catch-ups the watchdog starts; 0: never, and a person runs polyctl catchup. "
        "A scheduled catch-up spends the reviewer's quota"),
    "catchup.limit": Setting(
        1, int, 1, None, "project",
        "reviews and gate re-runs one scheduled catch-up may start"),
    "alarms.red_after_minutes": Setting(
        60, int, 1, None, "project",
        "minutes an orange alarm stands before it turns red and sends one e-mail"),
    "fanout.max_agents": Setting(
        12, int, 1, None, "project",
        "the most agents one fan-out may start"),
    "fanout.per_agent_tokens": Setting(
        50_000, int, 1, None, "project",
        "the token budget each fanned-out agent is given"),
    "fanout.window_reserve_pct": Setting(
        30, int, 0, 100, "project",
        "percent of the provider window a fan-out must leave unused"),
    "implementer.name": Setting(
        None, str, None, None, "project",
        "the implementer's name in mail file names; none: its adapter's actor name"),
    "architect.name": Setting(
        "architect", str, None, None, "project",
        "the architect's name in mail file names: its role's, never a model's (#72)"),
    "language": Setting(
        "en", str, None, None, "project",
        "en: the files polyctl init writes and the markers polyctl writes into mail are English; tr: Turkish. "
        "The markers of both are read in every project"),
    "lane.link_paths": Setting(
        [], list, None, None, "project",
        "paths polyctl lane start links into a new lane from the main checkout, such as untracked dependency "
        "directories; none: nothing is linked"),
    "lane.env": Setting(
        [], list, None, None, "project",
        "NAME=value lines polyctl lane start writes into a new lane's lane.env_file and gives its post-create command; "
        "{item}, {lane} and {path} stand for the lane's own"),
    "lane.env_file": Setting(
        ".env", str, None, None, "project",
        "the file at the top of a new lane that lane.env is written to; never one the lane already has"),
    "lane.post_create": Setting(
        [], list, None, None, "project",
        "the command a new lane runs before it is reported ready, as an argument list and never shell text; "
        "{item}, {lane} and {path} stand for the lane's own; none: nothing runs"),
    "lane.post_create_timeout": Setting(
        600, int, 1, None, "project",
        "seconds a new lane's post-create command may run before the lane is reported not ready"),
    "limits.max_write_lanes": Setting(
        2, int, 1, None, "project",
        "lanes polyctl lane start makes in this checkout, in any state, before it refuses another until one is removed"),
    "keyflip.rotation": Setting(
        "off", str, None, None, "machine",
        "on: before an actor starts on a spent window, keyflip rotates the machine's account; off: never"),
    "alarms.red_repeat_hours": Setting(
        6, int, 1, None, "machine",
        "hours before a red alarm that still stands e-mails again"),
    "alarms.reset_after_hours": Setting(
        2, int, 1, None, "machine",
        "hours of quiet after which an alarm episode is over"),
    "quota.block_percent": Setting(
        97, int, 1, 100, "machine",
        "a provider window used at or above this percent stops a wake or a nudge"),
    "architect.quota_window_hours": Setting(
        5, int, 1, None, "machine",
        "the architect's usage window, unless its limit names a week or a month; a reset named further away "
        "is not the one meant"),
    "heartbeat.retired_days": Setting(
        7, int, 1, None, "machine",
        "days of watchdog silence after which a project counts as retired, not dead"),
    "fleet.window_reserve_pct": Setting(
        20, int, 0, 100, "machine",
        "percent of the machine's provider window kept free before a report wake"),
    # Read before a gate run, `polyctl lock` and a lane start (MACHINE-PRESSURE). Machine settings on purpose: no flag skips
    # the reading, and a person who wants it off changes these, outside every repository an agent writes. The numbers
    # are those a working machine was gated with: idle to busy paged under 200 swap-ins a second and thrash in the
    # thousands; healthy work ran at 40 to 49% of memory free and at 10 GiB of disk, and none ran at a third of a GiB.
    "limits.refuse_above_swapins_per_sec": Setting(
        1500, int, 1, None, "machine",
        "swap-ins a second - the lower median of four one-second samples - above which a gate run and polyctl lock wait "
        "for the machine, then refuse, and a lane start refuses; swap used is never read"),
    "limits.refuse_below_free_memory_pct": Setting(
        15, int, 0, 100, "machine",
        "percent of memory free - memory_pressure's figure on macOS, MemAvailable on Linux - below which a gate run "
        "and polyctl lock wait for the machine, then refuse, and a lane start refuses; 0: never"),
    "limits.refuse_below_free_disk_gib": Setting(
        8, int, 0, None, "machine",
        "GiB free on the volume that holds the home, never /, below which a gate run and polyctl lock wait for the "
        "machine, then refuse, and a lane start refuses; 0: never"),
    "binaries.extra_dirs": Setting(
        [], list, None, None, "machine",
        "directories searched for agent binaries after PATH, before the usual install locations; "
        "a relative one is not searched"),
    "watchdog.bypass_adapters": Setting(
        [], list, None, None, "machine",
        "adapters whose implementer the watchdog may nudge with the flag that turns off their own sandbox; "
        "none: such a nudge is refused"),
    "review.api_providers": Setting(
        [], list, None, None, "machine",
        "OpenAI-compatible providers the API reviewer may ask, each `<word> <base URL> <variable holding its key, or file:<path> of a 0600 file>`; "
        "a reviewer names one as `<word>/<model>`; none: no provider"),
    "filters.probe_programs": Setting(
        ["rtk"], list, None, None, "machine",
        "programs polyctl doctor may run as a user-level shell-command filter hook, to prove it leaves measurements alone"),
    "hooks.probe_timeout_seconds": Setting(
        60, int, 5, 900, "machine",
        "seconds Git may take to run polyctl's pre-commit hook on the synthetic candidate that proves it is installed"),
    "filters.probe_timeout_seconds": Setting(
        5, int, 1, 60, "machine",
        "seconds a probed filter hook may take to answer for one measurement command before polyctl stops asking it"),
    "retention.events_kb": Setting(
        2048, int, 64, None, "machine",
        "kilobytes the machine's event log, ~/.polyctl/events.jsonl, keeps before its oldest lines go"),
}

# A setting whose values are words, and the words it takes. Any other value is unusable: set by
# hand, it is passed over for the default, and `polyctl doctor` names it.
CHOICES = {
    "mode": ("full", "lite"),
    "review.same_family": ("refused", "labeled"),
    "review.unstated_author": ("warn", "refuse"),
    "review.transport": ("spawn", "acp"),
    "language": ("en", "tr"),
    "pr.watch": ("off", "on"),
}

# A setting that weakens a guarantee is a person's act, on the record, as a waiver is (REVIEW-TIERS).
# `polyctl config set` and `unset` change it only with --by naming a person, never --machine, and append
# who did it - the name, the login, whether a terminal was attached - to .polyctl/ledger/opt-ins.jsonl.
# A value written into .polyctl/config.json by hand, which an agent that edits files can do, is not in
# force until a person's record says the same.
RECORDED = ("review.same_family", "review.unstated_author", "mode")

# What a setting counts as where its value is none it takes. The others fall to their default; one that refuses must not
# be opened by a misspelt word: `"Refuse"` read as `warn` (FAB-4945).
UNREADABLE = {"review.unstated_author": "refuse"}

_MISSING = object()


def default(key):
    value = SETTINGS[key].default
    return list(value) if isinstance(value, list) else value


def machine_path():
    from . import lib as A
    return os.environ.get("POLYCTL_SETTINGS") or os.path.join(A.HOME, ".polyctl", "settings.json")


_MACHINE_TEXT = {}


def machine_settings():
    """The machine's settings, as a document the caller owns.

    Every setting lookup read the file, 56 times in one `polyctl doctor --check`. Its text is
    kept against the path, size, mtime and inode it was read at, so another POLYCTL_SETTINGS
    or a changed file is read again, and it is parsed on every call: a caller that edits
    what it is given - `polyctl config set --machine` does - edits its own copy.
    """
    path = machine_path()
    try:
        state = os.stat(path)
        text = _MACHINE_TEXT.get((path, state.st_size, state.st_mtime_ns, state.st_ino))
        if text is None:
            with open(path, encoding=UTF8) as fh:
                opened = os.fstat(fh.fileno())
                text = fh.read()
            _MACHINE_TEXT.clear()
            _MACHINE_TEXT[(path, opened.st_size, opened.st_mtime_ns, opened.st_ino)] = text
        data = json.loads(text)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def lookup(document, key):
    node = document
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return _MISSING
        node = node[part]
    return node


def usable(key, value):
    """Whether a value can be used for this setting."""
    spec = SETTINGS[key]
    if key in CHOICES:
        return isinstance(value, str) and value in CHOICES[key]
    if spec.kind is int:
        if isinstance(value, bool) or not isinstance(value, int):
            return False
    elif spec.kind is float:
        try:
            finite = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
        except OverflowError:
            return False
        if not finite:
            return False
    elif spec.kind is str:
        return isinstance(value, str) and bool(value.strip()) and "/" not in value and "\\" not in value
    elif spec.kind is Location:
        return isinstance(value, str) and bool(value.strip())
    elif spec.kind is list:
        return isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value)
    if spec.minimum is not None and value < spec.minimum:
        return False
    if spec.maximum is not None and value > spec.maximum:
        return False
    return True


def expected(key):
    spec = SETTINGS[key]
    if key in CHOICES:
        return "one of " + ", ".join(CHOICES[key])
    if spec.kind is list:
        return "a list of non-empty strings"
    if spec.kind is Location:
        return "a repository URL or path"
    if spec.kind is str:
        return "a name with no path separator"
    words = {int: "a whole number", float: "a finite number"}[spec.kind]
    if spec.minimum is not None and spec.maximum is not None:
        return f"{words} from {spec.minimum} to {spec.maximum}"
    if spec.minimum is not None:
        return f"{words} of at least {spec.minimum}"
    return words


def resolve(cfg, key):
    """(value, source, problem) for one setting.

    A project setting is read from the project, then the machine; a machine
    setting from the machine only. The first usable value wins; one that is set
    but unusable is passed over and named in `problem`.
    """
    spec = SETTINGS[key]
    layers = [("machine", machine_settings())]
    if spec.scope == "project":
        layers.insert(0, ("project", cfg or {}))
    problem = None
    for source, document in layers:
        value = lookup(document, key)
        if value is _MISSING:
            continue
        if usable(key, value):
            return (list(value) if isinstance(value, list) else value), source, problem
        problem = problem or (f"{key} is set to {value!r} in the {source} settings, which is not "
                              f"{expected(key)}")
        if key in UNREADABLE:
            return UNREADABLE[key], source, problem
    return default(key), "default", problem


def get(cfg, key):
    return resolve(cfg, key)[0]


def parse(key, text):
    """A value from the command line, as the setting's kind, or ValueError."""
    spec = SETTINGS[key]
    if spec.kind is int:
        value = int(text)
    elif spec.kind is float:
        try:
            value = float(text)
        except OverflowError as exc:
            raise ValueError(f"{key} must be {expected(key)}") from exc
    elif spec.kind is list:
        value = [part.strip() for part in str(text).split(",") if part.strip()]
    else:
        value = str(text).strip()
    if not usable(key, value):
        raise ValueError(f"{key} must be {expected(key)}")
    return value


def assign(document, key, value):
    """Set or, with value _MISSING, remove one dotted key in a config document."""
    parts = key.split(".")
    node = document
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            if value is _MISSING:
                return document
            child = node[part] = {}
        node = child
    if value is _MISSING:
        node.pop(parts[-1], None)
    else:
        node[parts[-1]] = value
    return document


def write_machine(document):
    from .storage import replace_file_durably
    try:
        replace_file_durably(machine_path(), (json.dumps(document, indent=2, sort_keys=True) + "\n").encode(UTF8))
    finally:
        _MACHINE_TEXT.clear()      # the next read takes the file as it now is, whatever its timestamps say


def problems(cfg):
    """(key, text) for every setting whose effective value is not what was written.

    Covers values that are set but unusable, project settings placed where only
    the machine is read, and names under a settings group that polyctl does not read.
    """
    out = []
    machine = machine_settings()
    for key, spec in SETTINGS.items():
        _, _, problem = resolve(cfg, key)
        if problem:
            out.append((key, f"{problem}; polyctl uses {resolve(cfg, key)[0]!r}"))
        if spec.scope == "machine" and lookup(cfg or {}, key) is not _MISSING:
            out.append((key, f"{key} is set in the project, but it governs the whole machine and is read "
                             f"only from {machine_path()}: `polyctl config set {key} … --machine`"))
    groups = {key.split(".")[0] for key in SETTINGS if "." in key}
    for source, document in (("project", cfg or {}), ("machine", machine)):
        for group in sorted(groups):
            # Project roles also hold argv and adapter fields; machine roles are settings (TRIAGE-1-LOW).
            if source == "project" and group in ("implementer", "architect"):
                continue
            section = document.get(group)
            if not isinstance(section, dict):
                continue
            for name in sorted(section):
                if f"{group}.{name}" not in SETTINGS:
                    out.append((f"{group}.{name}", f"{group}.{name} in the {source} settings is not a setting "
                                                   "polyctl reads; `polyctl config list` shows the names"))
    for name in sorted(machine):
        if name not in SETTINGS and name not in groups:
            out.append((name, f"{name} in the machine settings is not a setting polyctl reads"))
    return out
