"""Quota and mail: fan-out, rotation, binaries, reports, the mail envelope, unread age, the message
store and its sync.

A part of src/polyctl/lib.py (#44): moved out byte for byte and run in its namespace by `_part`,
where it stood; it is not importable on its own.
"""


# ---- fan-out budget --------------------------------------------------------
#
# A coordinator that fans out to sub-agents has no gate of its own. One ran 47
# verification agents at once: 11 finished, 36 died with "session limit", two
# million tokens were spent and the answer was mostly missing. The watchdog's
# quota guard could not have helped — it watches the implementer's pool, and the
# fan-out was the coordinator's. This is the gate that was missing: a hard cap,
# the provider window as keyflip reports it, and the project's own record of
# what fan-outs cost, so the estimate is empirical after the first one.

def fanout_config(cfg):
    """The fan-out limits in force for this project (#74)."""
    return {name: settings.get(cfg, f"fanout.{name}")
            for name in ("max_agents", "per_agent_tokens", "window_reserve_pct")}


def _window_adapter():
    """The adapter whose quota command provider_window reads: the first, by id, that declares one."""
    return next((adapter for _, adapter in sorted(package_adapters().items())
                 if ((adapter.get("telemetry") or {}).get("quota") or {}).get("argv")), None)


def provider_window(name):
    """The machine-wide usage window keyflip reports for a provider, parsed.

    Read from the quota reading the status panel shows, kept for the adapter's window
    across polyctl's processes, so the panel and the verdict never disagree; this started the
    command again, through a shell, on every call. Returns {pct, window, resets_in,
    resets_s, raw} or None when no readable line exists — and None is reported as
    "unreadable", not as headroom.
    """
    adapter = _window_adapter()
    if adapter is None:
        return None
    for line in quota(adapter):
        if name.lower() not in line.lower():
            continue
        m = re.search(r"(\d+)\s*%", line)
        if not m:
            continue
        w = re.search(r"\b(\d+[hdw])\b", line)
        r = re.search(r"resets?\s+(?:in\s+)?([0-9hms ]+)", line)
        secs = 0
        if r:
            for n, u in re.findall(r"(\d+)\s*([hms])", r.group(1)):
                secs += int(n) * {"h": 3600, "m": 60, "s": 1}[u]
        return {"pct": int(m.group(1)), "window": w.group(1) if w else "?",
                "resets_in": r.group(1).strip() if r else "?", "resets_s": secs,
                "raw": line.strip()}
    return None


# ---- quota rotation is asked of keyflip, never written into config (#32) -----------------

def provider_of(argv):
    """The keyflip provider an actor's argv spends, as its adapter declares it (`quota.provider`), or None."""
    if not argv or not isinstance(argv[0], str):
        return None
    program = _program_name(argv[0])
    for ident, adapter in sorted(package_adapters().items()):
        provider = (adapter.get("quota") or {}).get("provider")
        if provider and program in {_program_name(name) for name in [ident, *adapter_binaries(adapter)]}:
            return provider
    return None


def rotate_if_exhausted(cfg, argv, who, on_wait=None):
    """Before an actor starts: rotate its provider's account through keyflip when the window is spent (#32).

    2026-09-07: kiro-cli hit its overage limit and every nudge failed silently for
    an hour, and the reviewer shared one Claude window with the architect. Account
    routing is keyflip's; polyctl only asks. keyflip.rotation is off unless a person
    turns it on, because a rotation is machine-wide and in place: it moves every
    session on that provider, so rotations are serialised under one machine lock
    and a window another actor already rotated is not rotated again. Returns
    {"ok", "provider", "rotated", "text"}; not ok means no account has headroom,
    and the caller surfaces that instead of spending the attempt. `on_wait` is called once the
    window is read spent, before the lock is waited on, so a caller that says it waits says so only
    then (REVIEW-START-DELAY).
    """
    provider = provider_of(argv)
    if settings.get(cfg, "keyflip.rotation") != "on" or not provider:
        return {"ok": True, "provider": provider, "rotated": False, "text": "rotation off"}
    ceiling = settings.get(None, "quota.block_percent")
    window = provider_window(provider)
    if not window or window["pct"] < ceiling:
        return {"ok": True, "provider": provider, "rotated": False, "text": "headroom"}
    from .storage import _exclusive_lock
    os.makedirs(os.path.join(HOME, ".polyctl"), exist_ok=True)
    if on_wait is not None:
        on_wait()
    with _exclusive_lock(os.path.join(HOME, ".polyctl", "keyflip-rotation.lock"), timeout=180):
        window = provider_window(provider)
        if window and window["pct"] < ceiling:
            return {"ok": True, "provider": provider, "rotated": False, "text": "another actor rotated first"}
        try:
            keyflip = program_path("keyflip")        # never one the current directory holds (WINDOWS-NO-CWD-EXEC)
            if keyflip is None:
                raise FileNotFoundError("keyflip is not on PATH")
            subprocess.run([keyflip, "next", "--strategy", "best"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        except Exception as exc:                      # a rotation that cannot run is not a headroom
            return {"ok": False, "provider": provider, "rotated": False,
                    "text": f"{provider} window {window['pct']}% used and keyflip could not rotate: {exc}"}
        # The kept reading is the window before the rotation: ask again, and an actor waiting on
        # this lock reads the rotated window, not the spent one it would rotate a second time.
        adapter = _window_adapter()
        if adapter is not None:
            forget_quota(adapter)
        after = provider_window(provider)
    if after and after["pct"] < ceiling:
        return {"ok": True, "provider": provider, "rotated": True,
                "text": f"rotated through keyflip for the {who}: {provider} now {after['pct']}% used"}
    return {"ok": False, "provider": provider, "rotated": True,
            "text": f"no {provider} account has headroom after rotating for the {who}"}


# ---- a usage limit's words are declared, not coded (QUOTA-PARK) --------------------------------
#
# A harness that hits its usage limit ends the turn with words of its own: a reply it writes in the
# model's place, a line its process prints as it exits. Each harness words them its own way, and the
# one pattern polyctl read them by was one harness's wording: another's limit was never read as one.

def quota_stops(adapter):
    """The usage-limit stops an adapter declares (`quota` → `stops`): [{"words", "hours"}]; [] for none.

    `words` is a regular expression that finds the words the harness stops on, and what it matches is
    the stop a person is told; a group named `epoch` in it holds the reset in epoch seconds, where the
    harness writes it so. `hours` is the longest the limit stands once it is hit: a reset its words name
    by the clock alone is the next such time within it, and one named further away than it is not the
    one meant. A stop without both, or whose words do not compile, is not read, and
    `quota_stop_problems` says why.
    """
    declared = (adapter or {}).get("quota")
    stops = declared.get("stops") if isinstance(declared, dict) else None
    found = []
    for stop in stops if isinstance(stops, list) else []:
        words, hours = (stop.get("words"), stop.get("hours")) if isinstance(stop, dict) else (None, None)
        if not isinstance(words, str) or not words or isinstance(hours, bool) \
                or not isinstance(hours, (int, float)) or hours <= 0:
            continue
        try:
            found.append({"words": re.compile(words), "hours": float(hours)})
        except re.error:
            continue
    return found


def quota_reset_path(adapter):
    """Where a reply the harness wrote in the model's place keeps the reset, in epoch seconds; "" where it keeps none.

    `quota` → `resets_at`: a harness that records the reset beside its words is read by it, and its
    words are read only where the record holds none.
    """
    declared = (adapter or {}).get("quota")
    path = declared.get("resets_at") if isinstance(declared, dict) else None
    return path if isinstance(path, str) else ""


def quota_stop_problems(adapter):
    """Each usage-limit stop an adapter declares that polyctl will not read, and why; [] when it reads them all (QUOTA-PARK).

    `quota_stops` passes such a stop over without a word, since a reading must not fail on a layer's
    mistake; `polyctl adapters validate` says why before anyone relies on the declaration.
    """
    declared = (adapter or {}).get("quota")
    if not isinstance(declared, dict):
        return []
    problems = []
    stops = declared.get("stops", [])
    if not isinstance(stops, list):
        return ["`quota.stops` must be a list of {words, hours}"]
    for number, stop in enumerate(stops, 1):
        words, hours = (stop.get("words"), stop.get("hours")) if isinstance(stop, dict) else (None, None)
        if not isinstance(words, str) or not words:
            problems.append(f"`quota.stops` #{number} must name its `words`, a regular expression")
        else:
            try:
                re.compile(words)
            except re.error as exc:
                problems.append(f"`quota.stops` #{number} words {words!r} do not compile: {exc}")
        if isinstance(hours, bool) or not isinstance(hours, (int, float)) or hours <= 0:
            problems.append(f"`quota.stops` #{number} must say in `hours` how long the limit stands, above 0")
    if "resets_at" in declared and not (isinstance(declared["resets_at"], str) and declared["resets_at"]):
        problems.append("`quota.resets_at` must be the path to the reset in the harness's own reply")
    return problems


def fanout_history(root, limit=20):
    p = os.path.join(root, ".polyctl", "ledger", "fanouts.jsonl")
    if not os.path.exists(p):
        return []
    rows = []
    for line in open(p, errors="replace", encoding=UTF8):
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass
    return rows[-limit:]


def record_fanout(root, agents, done=None, errors=None, tokens=None, note=None):
    """What a fan-out actually cost. The next verdict is estimated from this."""
    d = os.path.join(root, ".polyctl", "ledger")
    os.makedirs(d, exist_ok=True)
    rec = {"at": int(time.time()), "agents": int(agents)}
    if done is not None:
        rec["done"] = int(done)
    if errors is not None:
        rec["errors"] = int(errors)
    if tokens is not None:
        rec["tokens"] = int(tokens)
    if note:
        rec["note"] = note
    rec["limit_hit"] = bool(rec.get("errors")) and bool(
        re.search(r"limit|quota|429|rate", note or "", re.I))
    with open(os.path.join(d, "fanouts.jsonl"), "a", encoding=UTF8) as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def observed_per_agent_tokens(root):
    """Average tokens per agent over recorded fan-outs (errored agents spent too)."""
    tok = n = 0
    for r in fanout_history(root, 50):
        if r.get("tokens") and (r.get("done") or r.get("errors")):
            tok += r["tokens"]
            n += (r.get("done") or 0) + (r.get("errors") or 0)
    return int(tok / n) if n else None


def fanout_verdict(root, cfg, agents, per_agent_tokens=None, provider=None):
    """May a fan-out of this size start now?

    Three checks, each a fact the caller can see: the project's hard cap, whether
    a fan-out already hit this provider's limit inside the current window, and
    how much of the window keyflip says is left. The token estimate is shown, not
    gated on — a percentage window cannot be converted to tokens honestly — but
    it becomes empirical after the first recorded run.
    """
    fc = fanout_config(cfg)
    observed = observed_per_agent_tokens(root)
    per = per_agent_tokens or observed or fc["per_agent_tokens"]
    provider = provider or provider_of((cfg.get("architect") or {}).get("argv"))
    win = provider_window(provider) if provider else None
    reasons, verdict = [], "ok"
    if agents > fc["max_agents"]:
        verdict = "too-many"
        reasons.append(f"{agents} agents > max_agents {fc['max_agents']} — run in batches of "
                       f"{fc['max_agents']} and record each")
    now = time.time()
    span = 5 * 3600
    if win and win.get("window", "").endswith("h"):
        try:
            span = int(win["window"][:-1]) * 3600
        except ValueError:
            pass
    window_start = now - (span - win["resets_s"]) if win and win.get("resets_s") else now - span
    for r in reversed(fanout_history(root, 10)):
        if r.get("limit_hit") and r["at"] >= window_start:
            if verdict == "ok":
                verdict = "limit-hit-recently"
            reasons.append(f"a fan-out of {r['agents']} hit the provider limit "
                           f"{int((now - r['at']) / 60)}m ago ({r.get('errors')} errors); "
                           f"wait for the window to reset"
                           + (f" (in {win['resets_in']})" if win else ""))
            break
    if win:
        left = 100 - win["pct"]
        if left < fc["window_reserve_pct"]:
            if verdict == "ok":
                verdict = "window-low"
            reasons.append(f"{provider} window {win['pct']}% used, {left}% left < reserve "
                           f"{fc['window_reserve_pct']}%; resets in {win['resets_in']}")
    else:
        reasons.append((f"{provider} window unreadable (keyflip absent or no line)" if provider
                        else "no keyflip provider runs the architect's command, so no window to read")
                       + " — hard cap and history only")
    spent = sum(r.get("tokens") or 0 for r in fanout_history(root, 50) if r["at"] >= window_start)
    return {"verdict": verdict, "ok": verdict == "ok", "agents": agents,
            "per_agent_tokens": per,
            "per_agent_source": "arg" if per_agent_tokens else ("observed" if observed else "default"),
            "estimated_tokens": agents * per, "spent_this_window": spent,
            "window": win, "provider": provider, "max_agents": fc["max_agents"], "reasons": reasons}



# ---- binaries ----------------------------------------------------------------
#
# The architect was woken forty times in eleven hours and every wake died with
# "Claude Code 2.1.185 does not support this model". The binary was real, on
# PATH, and two hundred versions stale — an npm-global leftover in /usr/local
# whose node had long since moved under a version manager, where a current
# copy sat unused. `which` answers "the first one", and the first one is the
# wrong question. Ask "the newest one" and remember what it said.

# Where a harness installs itself outside the usual directories is its adapter's to declare
# (`detect.install_dirs`, #76), placed where such a directory always stood in the search.
class _SearchDirs:
    """_BIN_DIRS: the directories searched after PATH, the adapter-declared ones in place, read when searched.

    Built as a tuple at import, the list read every package adapter before any `polyctl`
    run did anything, though most runs never look for a binary. It iterates, indexes
    and answers `in` as that tuple did, and a test may still put a tuple in its place.
    """

    def _dirs(self):
        return (("~/.local/bin", "~/bin", "/usr/local/bin", "/opt/homebrew/bin")
                + tuple(sorted({d for adapter in package_adapters().values()
                                for d in (adapter.get("detect") or {}).get("install_dirs") or []}))
                + ("~/.npm-global/bin", "~/.volta/bin", "~/.asdf/shims"))

    def __iter__(self):
        return iter(self._dirs())

    def __getitem__(self, index):
        return self._dirs()[index]

    def __len__(self):
        return len(self._dirs())

    def __contains__(self, item):
        return item in self._dirs()

    def __repr__(self):
        return repr(self._dirs())


_BIN_DIRS = _SearchDirs()
_BIN_GLOBS = ("~/.local/share/fnm/node-versions/*/installation/bin",
              "~/.fnm/node-versions/*/installation/bin",
              "~/.nvm/versions/node/*/bin", "~/.local/share/mise/installs/node/*/bin")


def binary_candidates(name, path=None):
    """Every executable called `name` this machine has, PATH first, deduplicated.

    PATH is read as search_directories reads it, and every other directory searched is taken only
    when absolute: one relative to the current directory names a directory an agent writes
    (WINDOWS-NO-CWD-EXEC).
    """
    import glob as _glob
    dirs = search_directories(path or None)
    dirs += [os.path.expanduser(d) for d in settings.get(None, "binaries.extra_dirs")]
    dirs += [os.path.expanduser(d) for d in _BIN_DIRS]
    for g in _BIN_GLOBS:
        dirs += sorted(_glob.glob(os.path.expanduser(g)), reverse=True)
    dirs = [d for d in dirs if os.path.isabs(d)]
    exts = [""] + (os.environ.get("PATHEXT", ".EXE;.CMD;.BAT").split(";") if os.name == "nt" else [])
    seen, out = set(), []
    for d in dirs:
        for ext in exts:
            cand = os.path.join(d, name + ext.lower()) if ext else os.path.join(d, name)
            if not (os.path.isfile(cand) and os.access(cand, os.X_OK)):
                continue
            real = os.path.realpath(cand)
            if real in seen:
                continue
            seen.add(real)
            out.append(cand)
    return out


def runnable_binary(name):
    """The file polyctl starts for `name` without a shell: the first binary_candidates match this platform runs, or None.

    Windows starts a program by its extension, and an npm install puts an extensionless
    POSIX script beside the .cmd that cmd.exe found; there only a match with an extension
    is a program. Windows' own programs - PowerShell for the process table above all - come
    from its system directory alone (WINDOWS-NO-CWD-EXEC).
    """
    if os.name == "nt" and _program_name(name) in WINDOWS_SYSTEM_PROGRAMS:
        return program_path(name)
    return next((path for path in binary_candidates(name) if os.name != "nt" or os.path.splitext(path)[1]), None)


# Windows' own programs polyctl starts, by the name it starts each by, and where each lies in Windows' system
# directory: they are taken from there and from nowhere else (WINDOWS-NO-CWD-EXEC).
WINDOWS_SYSTEM_PROGRAMS = {"cmd": ("cmd.exe",), "where": ("where.exe",), "taskkill": ("taskkill.exe",),
                           "tasklist": ("tasklist.exe",), "schtasks": ("schtasks.exe",),
                           "powershell": ("WindowsPowerShell", "v1.0", "powershell.exe")}


def windows_system_directory():
    """Windows' system directory, %SystemRoot%\\System32 (WINDOWS-NO-CWD-EXEC).

    SystemRoot is set for every Windows process; where it names no absolute directory
    Windows itself is asked (procs.system_directory), and where it cannot be asked the
    directory is Windows' default one.
    """
    from . import procs
    for variable in ("SystemRoot", "SYSTEMROOT", "windir", "WINDIR"):
        system_root = os.environ.get(variable) or ""
        if os.path.isabs(system_root):
            return os.path.join(system_root, "System32")
    return procs.system_directory() or "C:\\Windows\\System32"


def search_directories(path=None):
    """The directories a program is looked for in: PATH's entries in its order, each absolute and none the current
    directory (WINDOWS-NO-CWD-EXEC).

    Windows looks for a program named without a directory in the current directory before PATH,
    an empty PATH entry is the current directory to shutil.which and to a POSIX shell alike, and
    a relative entry is a directory below it. polyctl runs in a tree an agent writes, so a program it
    left there under the name of one polyctl starts - a taskkill.exe, a git.bat - would run as the
    person. None of the three is searched, on any platform.
    """
    try:
        here = os.path.normcase(os.path.normpath(os.getcwd()))
    except OSError:
        here = None
    entries = (os.environ.get("PATH", os.defpath) if path is None else path).split(os.pathsep)
    # Each is absolute already, so it is only normalised: no entry is read against the current directory.
    return [entry for entry in entries
            if entry and os.path.isabs(entry) and os.path.normcase(os.path.normpath(entry)) != here]


def unsafe_path_entries(path=None):
    """The entries of PATH that are empty or relative: what search_directories passes over, as PATH writes them."""
    entries = (os.environ.get("PATH", "") if path is None else path).split(os.pathsep)
    return [entry for entry in entries if not entry or not os.path.isabs(entry)]


def polyctl_program():
    """The program that starts polyctl, by its absolute path: the polyctl on PATH, else the file this polyctl was started as when
    that is an absolute, executable one, else the clone's own bin/polyctl this polyctl runs from; None when none is. Never a
    bare `polyctl`, which a process started in a tree looks for there, nor one made absolute against the current directory
    (the review of WINDOWS-NO-CWD-EXEC). `polyctl mcp config` and the registration `polyctl init` writes both ask here, so they
    name the same polyctl (WINDOWS-NO-CWD-EXEC-4)."""
    found = program_path("polyctl")
    if found:
        return found
    first = sys.argv[0] if sys.argv else ""
    # Then the file it was started as, and a clone's own bin/polyctl, run as a module there (WINDOWS-NO-CWD-EXEC-4). A
    # Python source is no program a client starts: `python -m polyctl` was started as polyctl/__main__.py, which Windows calls
    # executable as it calls every file (the review of WINDOWS-NO-CWD-EXEC-4).
    for candidate in (first, os.path.join(REPO, "bin", "polyctl")):
        if os.path.isabs(candidate) and os.path.isfile(candidate) and os.access(candidate, os.X_OK) \
                and not candidate.lower().endswith((".py", ".pyw", ".pyc")):
            return candidate
    return None


def program_path(name, path=None):
    """The file polyctl starts for program `name`, or None: never one the current directory holds (WINDOWS-NO-CWD-EXEC).

    A name with a directory in it is taken as it is when absolute and never when relative,
    since it names a file in the current directory. On Windows taskkill, schtasks, tasklist,
    cmd, where and powershell are Windows' own, from its system directory and nowhere else.
    Every other program is looked for as shutil.which looks, honouring PATHEXT, in
    search_directories alone. Before Python 3.12 shutil.which on Windows looked in the
    current directory first whatever directories it was given, and from 3.12 it still does
    unless NoDefaultCurrentDirectoryInExePath is set, so an answer from there is set aside
    for the first one PATH's own directories hold.
    """
    import shutil
    name = str(name)
    if os.path.isabs(name):
        return shutil.which(name)
    if os.path.dirname(name):
        return None
    if os.name == "nt" and _program_name(name) in WINDOWS_SYSTEM_PROGRAMS \
            and os.path.splitext(name)[1].lower() in ("", ".exe"):
        program = os.path.join(windows_system_directory(), *WINDOWS_SYSTEM_PROGRAMS[_program_name(name)])
        return program if os.path.isfile(program) else None
    directories = search_directories(path)
    found = shutil.which(name, path=os.pathsep.join(directories))
    if found and os.name == "nt" and _in_current_directory(found):
        found = _first_program_in(name, directories)
    return found


def _in_current_directory(found):
    """Whether a program found is a file in the current directory itself."""
    try:
        here = os.path.normcase(os.path.abspath(os.getcwd()))
    except OSError:
        return False
    return os.path.isfile(found) and os.path.normcase(os.path.dirname(os.path.abspath(found))) == here


def _first_program_in(name, directories):
    """The first file in these directories that Windows starts for `name`: the name with each PATHEXT extension
    in turn, or the name alone when it ends in one."""
    extensions = [extension.lower() for extension in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";")
                  if extension]
    names = [name] if os.path.splitext(name)[1].lower() in extensions else [name + ext for ext in extensions]
    for directory in directories:
        for candidate in names:
            program = os.path.join(directory, candidate)
            if os.path.isfile(program):
                return program
    return None


def console_text(data):
    """What a Windows console program wrote to a pipe, as text: UTF-8 where it is that, else the OEM code page
    Windows' own programs write in (WINDOWS-SAY-WHY).

    schtasks wrote why it refused a task in the OEM code page - cp857 on a Turkish Windows - and polyctl
    read it as UTF-8: every letter outside ASCII in the line a person was shown came out as a
    replacement character. A console set to UTF-8 (chcp 65001) writes UTF-8, which is read first;
    OEM bytes are almost never valid UTF-8. Where no OEM code page can be asked, UTF-8 with
    replacements, as before.
    """
    try:
        return data.decode(UTF8)
    except UnicodeDecodeError:
        pass
    from . import procs
    return data.decode(procs.oem_encoding() or UTF8, "replace")


def _run_program(argv, cwd=None, timeout=20, stderr=subprocess.DEVNULL):
    """What sh() returned for these words, and the exit status, from the program started without a shell.

    ("", None) when the program is found nowhere, cannot be started or runs past the
    timeout: there the shell printed nothing. The program is looked for on the binary
    search path, so a launchd job whose PATH is minimal finds what a terminal finds; it
    reads nothing from standard input, and its standard error is discarded, as sh()
    discarded it, unless the caller keeps it in the answer (`subprocess.STDOUT`, `2>&1`).
    """
    program = runnable_binary(argv[0])
    if program is None:
        return "", None
    try:
        done = subprocess.run([program, *argv[1:]], cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=stderr, text=True, encoding=UTF8, errors="replace", timeout=timeout)
    except Exception:
        return "", None
    return done.stdout.strip(), done.returncode


def binary_version(path):
    """`path --version`, cached by (path, mtime) so a wake does not pay for it twice."""
    cache_p = os.path.join(HOME, ".polyctl", "binaries.json")
    try:
        cache = json.load(open(cache_p, encoding=UTF8))
    except (OSError, ValueError):
        cache = {}
    try:
        mtime = os.path.getmtime(os.path.realpath(path))
    except OSError:
        return ""
    ent = cache.get(path)
    if ent and ent.get("mtime") == mtime:
        return ent.get("version", "")
    out = ""
    try:
        # cwd=HOME: a version probe started from inside a repository would inherit
        # that cwd and read, for one cycle, as a turn running in it.
        r = subprocess.run([path, "--version"], capture_output=True, text=True, encoding=UTF8, errors="replace", timeout=25, cwd=HOME,
                           # The platform's separator: a colon ran Windows' last PATH entry into these (#71).
                           env=dict(os.environ, PATH=os.pathsep.join((os.environ.get("PATH", ""),
                                                                      os.path.dirname(os.path.realpath(path)),
                                                                      os.path.dirname(path)))))
        m = re.search(r"(\d+\.\d+\.\d+)", (r.stdout or "") + (r.stderr or ""))
        out = m.group(1) if m else ""
    except Exception:
        out = ""
    cache[path] = {"mtime": mtime, "version": out, "at": int(time.time())}
    try:
        os.makedirs(os.path.dirname(cache_p), exist_ok=True)
        json.dump(cache, open(cache_p, "w", encoding=UTF8))
    except OSError:
        pass
    return out


def _vtuple(v):
    return tuple(int(x) for x in v.split(".")) if v else (0,)


def resolve_binary(name, path=None):
    """(path, version) of the newest `name` on this machine; (None, "") if none.

    An absolute path is returned as-is with its version. Ties keep PATH order.
    """
    if os.path.isabs(name):
        return (name if os.access(name, os.X_OK) else None), binary_version(name) if os.path.exists(name) else ""
    best = (None, "")
    for cand in binary_candidates(name, path):
        v = binary_version(cand)
        if best[0] is None or _vtuple(v) > _vtuple(best[1]):
            best = (cand, v)
    return best


# ---- implementer reports ------------------------------------------------------

def _report_summary(path):
    try:
        for line in open(path, errors="replace", encoding=UTF8):
            if line.startswith("#"):
                return line.lstrip("# ").strip()
    except OSError:
        pass
    return ""


def bump_repeat(path, cfg=None):
    """Fold a repeated report into the standing one; keep its mtime (its age is the fact).

    The count is read from its line in either language and written back in the project's, so a
    report that stood before the project changed its language keeps counting (LANGUAGE-FILES).
    """
    try:
        st = os.stat(path)
        body = open(path, errors="replace", encoding=UTF8).read()
    except OSError:
        return 0
    label = "(?:" + "|".join(re.escape(form) for form in language.forms("repeat")) + ")"
    m = re.search(rf"^{label}: (\d+)", body, re.M)
    n = int(m.group(1)) + 1 if m else 2
    line = language.text(cfg, "mail.repeated", repeat=language.marker(cfg, "repeat"), n=n,
                         at=time.strftime('%Y-%m-%d %H:%M'))
    body = re.sub(rf"^{label}: \d+.*$", line, body, flags=re.M) if m else body.rstrip("\n") + "\n\n" + line + "\n"
    try:
        open(path, "w", encoding=UTF8).write(body)
        os.utime(path, (st.st_atime, st.st_mtime))
    except OSError:
        pass
    return n


def _name_time(name):
    m = re.match(r"(\d{8})-(\d{4})", name)
    if not m:
        return None
    try:
        return time.mktime(time.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M"))
    except ValueError:
        return None


def implementer_inbox(root, cfg):
    """Mail addressed to the implementer: not its own reports, not the watchdog's."""
    box = cfg.get("mailbox", "agent-mail")
    return [m for m in mailbox(root, box) if addressed_to(m, cfg, "implementer")]


def product_dirty(root, cfg, strict=False):
    """Uncommitted paths outside the coordination directories."""
    out = []
    # Not sh(): it strips its output, and the first line's leading status column
    # went with it - " M .polyctl/ledger/notices.jsonl" became "M .polyctl/...", the path
    # lost its first character, and a coordination file read as a product change.
    # Retirement needs a successful status read; advisory callers keep their fallback (TRIAGE-3-MEDIUM).
    try:
        status = _git_output(root, "status", "--porcelain").decode(UTF8, "replace")
    except Exception:
        if strict:
            raise RuntimeError("status unreadable; inspect the worktree and retry pruning")
        status = ""
    for line in status.split("\n"):
        if not line.strip():
            continue
        raw = line[3:].strip().strip('"')
        paths = [part.strip().strip('"') for part in raw.split(" -> ")]
        # A rename crossing the boundary is a product change; ignore it only
        # when both its old and new names are coordination state.
        if paths and all(_is_coordination_path(path, cfg) for path in paths):
            continue
        out.append(line)
    return out


def waiting_on_architect(root, cfg):
    """The implementer's standing request the architect has not answered.

    Returns (report, asked_at) when the newest implementer report asks for a
    decision, nothing addressed to the implementer arrived after it, and the
    board has nothing queued. Nudging in that state produces reports, not
    progress: eighty of them, once, at eight-minute intervals.
    """
    box = cfg.get("mailbox", "agent-mail")
    files = mailbox(root, box)
    reports = [m for m in files if to_architect(m, cfg) and not from_watchdog(m)
               and not from_architect(m, cfg)]
    if not reports:
        return None
    latest = reports[-1]
    p = os.path.join(root, box, latest)
    try:
        low = language.folded(open(p, errors="replace", encoding=UTF8).read(4000))
    except OSError:
        return None
    # In every language a project may choose, whichever this one writes (LANGUAGE-FILES).
    if not any(h in low for h in language.lowered("decision", "urgent") + ("## blocked",)):
        return None
    # Delivery is by deletion, so any file addressed to the implementer is
    # unread — whatever its timestamp. An answer written while the implementer
    # was repeating its request is older than the repeat and still the answer.
    if implementer_inbox(root, cfg):
        return None
    if board(root)["queued"]:
        return None
    return latest, _name_time(latest) or os.path.getmtime(p)


# ---- mail envelope, names, ledger --------------------------------------------

def mail_names(cfg):
    """(implementer, architect) mail names; defaults keep the historical files valid."""
    impl = (settings.get(cfg, "implementer.name") or implementer_actor_name(cfg)).strip()
    arch = settings.get(cfg, "architect.name").strip()
    return safe_slug(impl, "implementer"), safe_slug(arch, "architect")


# The architect's name in mail was a model's, "fable", by default (#72). A project that never named its architect
# wrote its mail to that name, so there it is still the architect's.
LEGACY_ARCHITECT_NAMES = ("fable",)


def architect_mail_names(cfg):
    """Every name a message may address the architect by: its own, the role's, and - where no project or machine
    names one - the name the default used to be (#72)."""
    arch = safe_slug(settings.get(cfg, "architect.name").strip(), "architect")
    names = {arch, "architect"}
    if settings.resolve(cfg, "architect.name")[1] == "default":
        # never the implementer's own name: its mail stays its own
        impl = mail_names(cfg)[0] if (cfg or {}).get("implementer") else ""
        names.update(legacy for legacy in LEGACY_ARCHITECT_NAMES if legacy != impl.lower())
    return names


def reviewer_mail_names(cfg):
    """Raw and note-normalized reviewer addresses: model ids may contain slashes or exceed 40 chars (TRIAGE-3-LOW)."""
    reviewer = (cfg or {}).get("reviewer") or {}
    routes = [reviewer, *(reviewer.get("fallbacks") or [])] if isinstance(reviewer, dict) else []
    names = set()
    for route in routes:
        if not isinstance(route, dict):
            continue
        for key in ("actor", "name", "id", "adapter"):
            if route.get(key):
                names.add(str(route[key]).strip())
        adapter = str(route.get("adapter") or "").strip()
        model = str(route.get("model") or "").strip()
        if adapter and model:
            names.add(f"{adapter}/{model}")
            names.add(f"{adapter}-reviewer-{model}")
        elif adapter:
            names.add(f"{adapter}-reviewer")
    return {"reviewer"} | names | {safe_slug(name) for name in names if name}


def implementer_mail_names(cfg):
    """Raw and note-normalized implementer addresses (MSG-FIX-1)."""
    impl = (cfg or {}).get("implementer") or {}
    names = {str(impl[key]).strip() for key in ("actor", "name", "id", "adapter")
             if isinstance(impl, dict) and str(impl.get(key) or "").strip()}
    names.add(mail_names(cfg)[0])
    return {"implementer"} | names | {safe_slug(name) for name in names if name}


def to_implementer(name, cfg):
    return any(f"-to-{impl.lower()}-" in name.lower() for impl in implementer_mail_names(cfg))


def to_reviewer(name, cfg):
    """Reviewer mail must not become implementer work (TRIAGE-3-LOW)."""
    return any(f"-to-{reviewer.lower()}-" in name.lower() for reviewer in reviewer_mail_names(cfg))


def to_architect(name, cfg):
    return any(f"-to-{arch}-" in name for arch in architect_mail_names(cfg))


def from_architect(name, cfg):
    """Whether a mail was written by the architect, read from its sender field (#18)."""
    found = re.match(r"^\d{8}-\d{4}-(.+?)-to-", name)
    return bool(found) and found.group(1).lower() in {arch.lower() for arch in architect_mail_names(cfg)}


def notice_recently_recorded(root, key, window):
    """Was this key recorded inside the window at all, delivered or held (#69)?

    An architect-audience notice is recorded unsent by design, so a check on sent
    rows never held for one, and the same anomaly wrote a row every cycle. The whole
    window counts, whatever the ledger still holds (NOTICE-WINDOW).
    """
    return _notice_within(root, key, window, sent=False)


SECRET_PATTERNS = (
    r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{16,}",
    r"gh[pousr]_[A-Za-z0-9]{20,}",
    r"(?:xox[abprs]|xapp)-[A-Za-z0-9-]{10,}",
    r"AKIA[0-9A-Z]{16}",
    r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{16,}",
    r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
    r"[A-Za-z0-9+_=-]{40,}",
)


# What polyctl writes into a repository is scanned for credentials first (#48). Named rules,
# so a redaction says what it removed; hex digests (commit ids, sha256 values) match
# none of them, which is why the generic long-token rule `redact` uses is not here.
EVIDENCE_RULES = (
    ("private-key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    ("anthropic-key", r"(?<![A-Za-z0-9_])sk-ant-[A-Za-z0-9_-]{16,}"),
    ("openai-key", r"(?<![A-Za-z0-9_])sk-(?:proj-)?[A-Za-z0-9_-]{20,}"),
    ("github-token", r"(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    # Slack's app-level tokens begin `xapp-` (EVIDENCE-SCAN-2).
    ("slack-token", r"(?:xox[abprs]|xapp)-[A-Za-z0-9-]{10,}"),
    ("aws-access-key", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("jwt", r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    ("bearer-token", r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}"),
    # The name is read with what an environment puts before it - DB_PASSWORD, CLIENT_SECRET, NPM_TOKEN,
    # AWS_SECRET_ACCESS_KEY - where `\b` is no boundary after an underscore and none of them matched
    # (EVIDENCE-SCAN-2). A bare `token` is polyctl's own grant id, and a name that goes on past the secret word
    # (`password_env`, `secret_file`) names where one is kept, not the secret; neither is read.
    ("assigned-secret", r"(?i)(?<![A-Za-z0-9])(?:[A-Za-z0-9]+_)*(?:api[_-]?key|secret(?:[_-]access)?(?:[_-]key)?|"
                        r"password|passwd|(?:access|auth)[_-]?token|[A-Za-z0-9]+_token|private[_-]?key)"
                        r"(?![A-Za-z0-9_])[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9+/_.=-]{12,}"),
)


def scan_evidence(text):
    """(text with every credential-shaped string replaced by `[redacted:<rule>]`, the rules that hit)."""
    out = str(text if text is not None else "")
    hits = []
    for rule, pattern in EVIDENCE_RULES:
        out, count = re.subn(pattern, f"[redacted:{rule}]", out)
        if count:
            hits.append(rule)
    return out, hits


def scan_record(value):
    """A JSON-shaped value with every string in it scanned (#48)."""
    if isinstance(value, str):
        return scan_evidence(value)[0]
    if isinstance(value, dict):
        return {key: scan_record(item) for key, item in value.items()}
    if isinstance(value, list):
        return [scan_record(item) for item in value]
    return value


def redact(text):
    """Text from an agent's own output with anything token-shaped masked (#69).

    A wake or nudge log merges a model's prose with its process's errors, and a
    line of it went to the committed notices ledger, Telegram and e-mail. What
    leaves the log is masked first.
    """
    out = str(text or "")
    for pattern in SECRET_PATTERNS:
        out = re.sub(pattern, "[redacted]", out)
    return out


def record_actor_flags(root, actor, flags, reason):
    """Record a flag polyctl adds to an actor's argv, with why, each time that changes (#69)."""
    from .storage import append_jsonl, read_jsonl
    path = os.path.join(root, ".polyctl", "ledger", "actor-flags.jsonl")
    try:
        rows = read_jsonl(path)
    except Exception:
        rows = []
    last = next((row for row in reversed(rows)
                 if isinstance(row, dict) and row.get("actor") == actor), None)
    if last and last.get("flags") == list(flags) and last.get("reason") == reason:
        return last
    return append_jsonl(path, {"at": int(time.time()), "actor": actor,
                               "flags": list(flags), "reason": reason})


def from_watchdog(name):
    return name.startswith("watchdog-to-") or "-watchdog-to-" in name


from contextlib import ExitStack as _MailHolds, contextmanager as _mail_contextmanager

MAILBOX_REFUSED = "the mailbox must be a folder inside the project"


class MailboxRefused(OSError):
    """The project's `mailbox` is no folder inside the project, so no mail is read or written there (FAB-1600)."""


def mail_directory(root, cfg):
    box = contained_mailbox(root, cfg.get("mailbox", "agent-mail"))
    if box is None:
        raise MailboxRefused(MAILBOX_REFUSED)
    return box


@_mail_contextmanager
def held_mailbox(root, cfg, make=False):
    """The mailbox folder, looked up as this is entered and held open until it is left (FAB-1600).

    A caller that takes the mail lock enters this inside it, right before it uses the folder, and reaches each
    message through storage's `_tree_*` helpers, which take what this yields. None where there is no such folder
    yet and `make` is false. MailboxRefused where it is no folder inside the project.
    """
    from . import storage
    top = os.path.realpath(root)
    parts = os.path.relpath(mail_directory(root, cfg), top).split(os.sep)
    with _MailHolds() as held:
        try:
            folder = held.enter_context(storage._tree_folder(top, parts, make))
        except storage.InTheWay as exc:
            raise MailboxRefused(f"{MAILBOX_REFUSED}: {exc}") from exc
        yield folder


def message_text(root, cfg, name):
    """The text of one message in the mailbox. FileNotFoundError where it is not there; storage.InTheWay where what
    has its name is no regular file (FAB-1600)."""
    from .storage import _tree_bytes
    with held_mailbox(root, cfg) as box:
        data = None if box is None else _tree_bytes(box, name)
    if data is None:
        raise FileNotFoundError(f"no message {name} in the mailbox")
    return _mail_text(data)


def remove_message(root, cfg, name):
    """Take one message's file out of the mailbox, under the lock its writer holds until it is whole (FAB-1600)."""
    from .storage import _exclusive_lock, _tree_unlink
    with _exclusive_lock(os.path.join(root, ".polyctl", "mail", "write.lock")), held_mailbox(root, cfg) as box:
        if box is None:
            raise FileNotFoundError(f"no message {name} in the mailbox")
        _tree_unlink(box, name)


def write_mail(root, cfg, name, body, meta=None):
    """Every mail polyctl itself writes goes through here: envelope first, prose after.

    The body stays Markdown — agents and people read it. The envelope is a small
    front-matter block a program can read without parsing prose: kind, from, to,
    slice, time, id. And every write is mirrored to `.polyctl/ledger/mail.jsonl`, so
    that delivery-by-deletion stops deleting the record: a mailbox that was
    emptied is still searchable, and "how long did that request stand" has an
    answer after the file is gone.
    """
    meta = dict(meta or {})
    meta.setdefault("polyctl", 1)
    meta.setdefault("at", time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    # The address is the role; the name beside it is display (#31).
    meta.setdefault("from_role", role_of(meta.get("from"), cfg))
    meta.setdefault("to_role", role_of(meta.get("to"), cfg))
    order = ["polyctl", "id", "kind", "from", "from_role", "to", "to_role", "slice", "at"]
    keys = [k for k in order if k in meta] + [k for k in meta if k not in order]
    meta = scan_record(meta)
    body = scan_evidence(body)[0]                     # scanned before it is written (#48)
    # A handled message leaves its view but still owns its ID. Serialize allocation through
    # recording so a concurrent writer cannot reuse an ID after the view vanishes (TRIAGE-2-MEDIUM).
    from .storage import _exclusive_lock, open_new_text
    with _exclusive_lock(os.path.join(root, ".polyctl", "mail", "write.lock")):
        reserved = {row.get("id") for row in mail_log(root, limit=None) if isinstance(row, dict)}
        reserved.update(row.get("id") for row in mail_store_rows(root))
        store = os.path.join(root, ".polyctl", "mail", "store")
        if os.path.isdir(store):
            reserved.update(os.listdir(store))
        stem, extension = os.path.splitext(name)
        attempt = 1
        with held_mailbox(root, cfg, make=True) as box:
            while True:
                if name in reserved:
                    attempt += 1
                    name = f"{stem}-{attempt}{extension}"
                    continue
                try:
                    fh = open_new_text(os.path.join(root, cfg.get("mailbox", "agent-mail"), name), folder=box)
                    break
                except FileExistsError:
                    attempt += 1
                    name = f"{stem}-{attempt}{extension}"
            meta["id"] = name
            if "id" not in keys:
                keys.insert(1, "id")
            head = "---\n" + "".join(f"{k}: {meta[k]}\n" for k in keys if meta[k] not in (None, "")) + "---\n"
            with fh:
                fh.write(head + body.lstrip("\n"))
        summary = _mail_body_summary(body)
        mail_ledger_append(root, {"event": "written", "id": name, "kind": meta.get("kind"),
                                  "from": meta.get("from"), "to": meta.get("to"),
                                  "slice": meta.get("slice"), "summary": summary[:200]})
    # Named, never quoted: the log is read by programs a message's body was not written for (EVENTS-LOG).
    emit_event(root, "mail-sent", {"message": name, "kind": meta.get("kind"), "from": meta.get("from"),
                                   "to": meta.get("to")})
    # Mail polyctl writes reaches the append-only store at once: it reached it at the next reconcile, and a view
    # file removed before then took its message with it (MESSAGE-STORE-2). The view file stands whatever the
    # store says; one the store cannot take now is taken at the next reconcile, and the doctor names a store
    # it cannot read.
    if mail_store_mode(root) == "append-only":
        try:
            ingest_mail(root, cfg)
        except Exception:
            pass
    return name


def _mail_text(data):
    """A mail file's bytes as the text a file opened for reading gives: UTF-8, each line ending a newline."""
    return data.decode(UTF8, "replace").replace("\r\n", "\n").replace("\r", "\n")


def mail_meta(path):
    """The envelope of a mail file, or {} for a file written without one."""
    try:
        head = open(path, errors="replace", encoding=UTF8).read(2000)
    except OSError:
        return {}
    return mail_envelope(head)


def mail_envelope(text):
    """The envelope a mail's text opens with, or {} for one written without it."""
    head = text[:2000]
    if not head.startswith("---\n"):
        return {}
    end = head.find("\n---", 4)
    if end < 0:
        return {}
    out = {}
    for line in head[4:end].split("\n"):
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip()
    return out


# ---- unread age escalates on the ladder (#30) --------------------------------------------

MAIL_CLASSES = ("fyi", "needs-read", "needs-decision", "urgent")
_DECISION_KINDS = language.words("decision-kinds")        # in every language, whichever the project writes
_FYI_KINDS = language.words("fyi-kinds")
_URGENT_KINDS = tuple(word.lower() for word in language.forms("urgent-kind"))


def mail_class(name, meta=None, body=""):
    """What a message asks of whoever reads it: fyi, needs-read, needs-decision or urgent (#30).

    Declared in the envelope (`class:`) when the writer said; otherwise read from
    its kind and its headings, the way the watchdog already reads a request.
    """
    meta = meta or {}
    declared = str(meta.get("class") or "").strip().lower()
    if declared in MAIL_CLASSES:
        return declared
    kind = str(meta.get("kind") or "").strip().lower()
    if not kind:
        found = re.match(r"^\d{8}-\d{4}-.+?-to-.+?-([a-z]+)-", name, re.I)
        kind = found.group(1).lower() if found else ""
    low = language.folded(body or "")
    if kind in _DECISION_KINDS or any(mark in low for mark in language.lowered("decision")):
        return "needs-decision"
    if kind in _URGENT_KINDS or any(k.upper() in (body or "").upper() for k in URGENT_MARKERS):
        return "urgent"
    return "fyi" if kind in _FYI_KINDS else "needs-read"


def is_urgent_mail(name, meta=None, body=""):
    """Whether a message carries an urgent class, kind or heading, even when it also asks for a decision (MSG-FIX-1)."""
    meta = meta or {}
    declared = str(meta.get("class") or "").strip().lower()
    if declared == "urgent":
        return True
    if declared in ("fyi", "needs-read"):
        return False
    kind = str(meta.get("kind") or "").strip().lower()
    if not kind:
        found = re.match(r"^\d{8}-\d{4}-.+?-to-.+?-([a-z]+)-", name, re.I)
        kind = found.group(1).lower() if found else ""
    return kind in _URGENT_KINDS or any(k.upper() in (body or "").upper() for k in URGENT_MARKERS)


def mail_recipient_role(name, cfg, meta=None, root=None):
    """The normalized recipient role for a mail message, or None when unknown (MSG-FIX-1)."""
    cfg = cfg or {}
    if meta is None and root:
        box = cfg.get("mailbox", "agent-mail")
        path = os.path.join(root, box, name)
        if os.path.exists(path):
            meta = mail_meta(path)
    meta = meta or {}
    for field in ("to_role", "to"):
        val = meta.get(field)
        if val:
            resolved = normalise_mail_party(val, cfg)
            if resolved:
                return resolved
    low = name.lower()
    if "-to-anyone-" in low:
        return "anyone"
    if "-to-admin-" in low:
        return "admin"
    if "-to-person-" in low or "-to-human-" in low or "-to-owner-" in low:
        return "person"
    if to_architect(name, cfg):
        return "architect"
    if to_reviewer(name, cfg):
        return "reviewer"
    if to_implementer(name, cfg):
        return "implementer"
    matched = re.match(r"^(?:\d{8}-\d{4}-)?.+?-to-(.+?)-[A-Za-z]+(?:-|\.)", name)
    if matched:
        resolved = normalise_mail_party(matched.group(1), cfg)
        if resolved:
            return resolved
    if from_watchdog(name):
        return "architect"
    return None


def _handled_by_reader(root, name, reader):
    """Whether `reader` has already consumed/handled `name` (for per-reader handoff/'anyone' mail)."""
    if not root or not reader:
        return False
    norm_reader = normalise_mail_party(reader, None) or str(reader).strip().lower()
    for row in mail_log(root, 5000):
        if row.get("event") == "consumed" and row.get("id") == name:
            by = normalise_mail_party(row.get("by"), None) or str(row.get("by") or "").strip().lower()
            if by == norm_reader:
                return True
    for row in mail_store_rows(root):
        if row.get("event") == "handled" and row.get("id") == name:
            by = normalise_mail_party(row.get("by"), None) or str(row.get("by") or "").strip().lower()
            if by == norm_reader:
                return True
    return False


def _already_acknowledged(root, cfg, mid, reader):
    """Whether literal message `mid` belonged to `reader` (or 'anyone') and was consumed by `reader` (MSG-FIX-1)."""
    if not root or not mid or not reader:
        return False
    norm_reader = normalise_mail_party(reader, cfg) or str(reader).strip().lower()
    log_rows = [r for r in mail_log(root, None) if isinstance(r, dict) and r.get("id") == mid]
    store_rows = [r for r in mail_store_rows(root) if isinstance(r, dict) and r.get("id") == mid]
    meta = {}
    for r in reversed(log_rows):
        if r.get("event") == "written" and r.get("to"):
            meta = {"to": r.get("to")}
            break
    if not meta:
        for r in reversed(store_rows):
            if r.get("event") == "message" and r.get("to"):
                meta = {"to": r.get("to")}
                break
    if not meta and os.path.exists(_store_path(root, mid)):
        meta = mail_meta(_store_path(root, mid))
    target = mail_recipient_role(mid, cfg, meta=meta or None, root=root)
    if target not in (norm_reader, "anyone"):
        return False
    for r in log_rows:
        if r.get("event") == "consumed":
            by = normalise_mail_party(r.get("by"), cfg) or str(r.get("by") or "").strip().lower()
            if by == norm_reader or (not by and target == norm_reader):
                return True
    for r in store_rows:
        if r.get("event") == "handled":
            by = normalise_mail_party(r.get("by"), cfg) or str(r.get("by") or "").strip().lower()
            if by == norm_reader or (not by and target == norm_reader):
                return True
    return False


def addressed_to(name, cfg, role=None, root=None):
    """Whether a message is for `role` (or 'person' when `role` is None).

    A mail is read and consumed only by its addressee; 'anyone'/handoff mail is
    visible to every role and consumed per reader (MSG-FIX-1).
    """
    reader = normalise_mail_party(role, cfg) if role else "person"
    if role and (reader is None or reader == "anyone"):
        return False
    r_root = root or (cfg or {}).get("root")
    target = mail_recipient_role(name, cfg, root=r_root)
    if target is None or target == "watchdog":
        return False
    if target == "anyone":
        if r_root and _handled_by_reader(r_root, name, reader):
            return False
        return True
    return target == reader


def mail_seen(root, names, by):
    """Record, once each per reader, that messages were put in front of their reader (#30, MSG-FIX-1).

    Seeing is not handling: handling stays deletion, and a message seen and not
    yet handled is still in the mailbox. What this separates is "nobody has been
    shown it" from "someone is working on it".
    """
    if not names:
        return []
    reader = normalise_mail_party(by, None) or str(by or "person").strip().lower()
    already = {
        (row.get("id"), normalise_mail_party(row.get("by"), None) or str(row.get("by") or "person").strip().lower())
        for row in mail_log(root, 5000)
        if row.get("event") == "seen"
    }
    fresh = [name for name in names if (name, reader) not in already]
    for name in fresh:
        mail_ledger_append(root, {"event": "seen", "id": name, "by": reader})
    return fresh


def unseen_messages(root, cfg):
    """Messages in the mailbox neither their addressee nor a person has been shown, oldest first (#30)."""
    box = cfg.get("mailbox", "agent-mail")
    rows = mail_log(root, 5000)
    seen_pairs = {
        (row.get("id"), normalise_mail_party(row.get("by"), cfg) or str(row.get("by") or "person").strip().lower())
        for row in rows
        if row.get("event") == "seen"
    }
    seen_any = {row.get("id") for row in rows if row.get("event") == "seen"}
    written = {row.get("id"): row.get("at") for row in rows if row.get("event") == "written"}
    out = []
    for name in mailbox(root, box):
        if from_watchdog(name):
            continue
        path = os.path.join(root, box, name)
        meta = mail_meta(path)
        target = mail_recipient_role(name, cfg, meta=meta, root=root)
        if target in ("anyone", None):
            if name in seen_any:
                continue
        elif (name, target) in seen_pairs or (name, "person") in seen_pairs:
            continue
        # A message whose body cannot be read, or whose written time in the ledger is no number, is still one
        # nobody has been shown: it was dropped, and a decision request so read never climbed the ladder. It is
        # classed by its name and envelope, and aged by its file (UNREAD-AGE-2).
        try:
            with open(path, errors="replace", encoding=UTF8) as fh:
                body = fh.read(1_000_000)
        except OSError:
            body = ""
        try:
            at = float(written.get(name))
        except (TypeError, ValueError):
            try:
                at = os.path.getmtime(path)
            except OSError:
                continue                                   # gone since the listing
        out.append({"id": name, "class": mail_class(name, meta, body), "at": at,
                    "age": max(0.0, time.time() - at)})
    return sorted(out, key=lambda message: message["at"])


# ---- nothing is deleted to prove it was handled (#80) ------------------------------------

MAIL_STORE_CHAIN = "polyctl-mail-store-row-v1"


def mail_store_mode(root):
    """`append-only` when the project has switched its mailbox to the store, else `deletion` (#80)."""
    try:
        return settings.get(load_config(root, record=False), "mail.store")
    except Exception:
        return "deletion"


def mail_store_rows(root):
    from .storage import read_chained_jsonl
    return [row for row in read_chained_jsonl(os.path.join(root, ".polyctl", "ledger", "mail-store.jsonl"), MAIL_STORE_CHAIN)
            if isinstance(row, dict)]


def _mail_store_append(root, row):
    from .storage import append_chained_jsonl
    return append_chained_jsonl(os.path.join(root, ".polyctl", "ledger", "mail-store.jsonl"),
                                scan_record(dict(row, at=int(time.time()))), MAIL_STORE_CHAIN)


def _store_path(root, mid):
    return os.path.join(root, ".polyctl", "mail", "store", os.path.basename(mid))


def ingest_mail(root, cfg):
    """Take every message in the mailbox view into the append-only store, once (#80).

    A body stored with no row - the row's append failed after the body landed, and the view was
    removed before the next reconcile - is taken from the store itself; only the view was read,
    and the message was gone from the queue with its body orphaned (MESSAGE-STORE-3).

    The listing and the copy run under the lock `write_mail` holds while it creates the file and
    writes the body, so ingest sees a file only after that write has finished. An empty view is
    left for the next pass. Callers do not reach here while that lock is already held: `write_mail`
    appends its ledger row inside the lock and calls this only after releasing it. The lock is not
    re-entrant.
    """
    from .storage import InTheWay, _exclusive_lock, _tree_bytes, replace_file_durably
    with _exclusive_lock(os.path.join(root, ".polyctl", "mail", "write.lock")), held_mailbox(root, cfg) as box:
        known = {row.get("id") for row in mail_store_rows(root) if row.get("event") == "message"}
        views = set() if box is None else set(os.listdir(box))
        store = os.path.join(root, ".polyctl", "mail", "store")
        stored = set(os.listdir(store)) if os.path.isdir(store) else set()
        taken = []
        for name in sorted(views | stored):
            if name == "README.md" or not name.endswith(".md") or name in known:
                continue
            try:
                data = _tree_bytes(box, name) if name in views else None
            except InTheWay:
                data = None                            # a link, a folder or a pipe is no message
            in_views = data is not None
            if not in_views:
                if name not in stored:
                    continue
                with open(_store_path(root, name), "rb") as fh:
                    data = fh.read()
            if in_views and len(data) == 0:
                continue                               # the body is not in the file yet; the next ingest takes it
            if not in_views and data.startswith(b"polyctl-mail-stub v1\n"):
                continue
            if in_views:
                replace_file_durably(_store_path(root, name), data)
            meta = mail_envelope(_mail_text(data))
            _mail_store_append(root, {"event": "message", "id": name,
                                      "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
                                      "from": meta.get("from"), "to": meta.get("to"), "kind": meta.get("kind")})
            taken.append(name)
        return taken


def unhandled_messages(root):
    """The unhandled queue, derived: every stored message with no handling record (#80)."""
    rows = mail_store_rows(root)
    handled = {row.get("id") for row in rows if row.get("event") == "handled"}
    return sorted({row.get("id") for row in rows if row.get("event") == "message"} - handled)


def handle_message(root, cfg, mid, by, outcome):
    """Record that a message was handled, by whom and how; its view file then goes, its record never (#80)."""
    import stat
    from .storage import _tree_stat, _tree_unlink
    with held_mailbox(root, cfg) as box:
        if mid not in unhandled_messages(root):
            return False
        _mail_store_append(root, {"event": "handled", "id": mid, "by": by, "outcome": outcome})
        try:
            if box is not None and stat.S_ISREG(_tree_stat(box, mid).st_mode):
                _tree_unlink(box, mid)
        except FileNotFoundError:
            pass
    return True


def message_body(root, mid):
    """A stored message's bytes, read through a compaction stub when it has one (#80)."""
    import gzip
    try:
        with open(_store_path(root, mid), "rb") as fh:
            data = fh.read()
    except OSError:
        data = None
    if data is not None and data.startswith(b"polyctl-mail-stub v1\n"):
        archive = data.decode(UTF8).split("archive: ", 1)[1].strip()
        with gzip.open(os.path.join(root, archive), "rb") as fh:
            return fh.read()
    return data


def sync_mail_view(root, cfg):
    """Make the mailbox view the derived queue: restore what was removed unhandled, drop what was handled (#80).

    An agent may delete a view file; that removes nothing. The message comes back
    until someone records handling it, because the actor deciding what was handled
    must not also be able to erase the question.
    """
    import stat
    from .storage import _tree_replace_bytes, _tree_stat, _tree_unlink
    queue = set(unhandled_messages(root))
    restored, dropped = [], []
    with held_mailbox(root, cfg, make=bool(queue)) as box:
        for mid in sorted(queue):
            try:
                missing = stat.S_ISLNK(_tree_stat(box, mid).st_mode)       # a link in its place is not the message
            except FileNotFoundError:
                missing = True
            body = message_body(root, mid) if missing else None
            if body is not None:
                _tree_replace_bytes(box, mid, body)
                restored.append(mid)
        stored = {row.get("id") for row in mail_store_rows(root) if row.get("event") == "message"}
        for name in ([] if box is None else sorted(os.listdir(box))):
            if name in stored and name not in queue:
                _tree_unlink(box, name)
                dropped.append(name)
    return restored, dropped


def compact_messages(root, days, now=None):
    """Collapse stored bodies older than `days` to a stub with their digest and an archive pointer (#80)."""
    import gzip
    from .storage import replace_file_durably
    cutoff = (time.time() if now is None else now) - days * 86400
    compacted = []
    done = {row.get("id") for row in mail_store_rows(root) if row.get("event") == "compacted"}
    for row in mail_store_rows(root):
        mid = row.get("id")
        if row.get("event") != "message" or mid in done or float(row.get("at") or 0) > cutoff:
            continue
        path = _store_path(root, mid)
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            continue
        archive = f".polyctl/mail/archive/{mid}.gz"
        if data.startswith(b"polyctl-mail-stub v1\n"):
            # A compaction whose record did not land left its stub, and its archive holds the body: the stub
            # was read as the body and written over the archive, and the words were gone. The record is what
            # was missing (MESSAGE-STORE-2).
            _mail_store_append(root, {"event": "compacted", "id": mid, "archive": archive, "digest": row.get("digest")})
            compacted.append(mid)
            done.add(mid)
            continue
        os.makedirs(os.path.dirname(os.path.join(root, archive)), exist_ok=True)
        # The archive is written as durably as the stub that replaces the body: written plainly, a crash could
        # leave a stub pointing at an archive that never reached the disk (MESSAGE-STORE-2).
        replace_file_durably(os.path.join(root, archive), gzip.compress(data, mtime=0))
        replace_file_durably(path, f"polyctl-mail-stub v1\ndigest: {row.get('digest')}\narchive: {archive}\n".encode(UTF8))
        _mail_store_append(root, {"event": "compacted", "id": mid, "archive": archive, "digest": row.get("digest")})
        compacted.append(mid)
        done.add(mid)                   # two writers can each have stored it: it is compacted once
    return compacted


ROOM_SEARCH_MAX_BYTES = 65_536


def _mail_body_summary(text):
    """First heading or first non-empty body line after any YAML front matter (ADMIN-FINDINGS-1)."""
    body = text or ""
    if body.startswith("---\n"):
        end = body.find("\n---\n", 4)
        if end != -1:
            body = body[end + 5:]
    lines = body.split("\n")
    return (
        next((line.lstrip("# ").strip() for line in lines if line.startswith("#")), "")
        or next((line.strip() for line in lines if line.strip()), "")
    )


def _file_contains_folded(path, needle):
    """Stream `path` in chunks so searches beyond 64 KiB match without loading unbounded memory (MSG-FIX-1)."""
    overlap = max(256, len(needle) * 4)
    tail = ""
    try:
        with open(path, errors="replace", encoding=UTF8) as fh:
            while True:
                chunk = fh.read(ROOM_SEARCH_MAX_BYTES)
                if not chunk:
                    break
                if needle in language.folded(tail + chunk):
                    return True
                tail = (tail + chunk)[-overlap:]
    except OSError:
        return False
    return False


def _room_search_hit(project, mid, state, at_val, text, needle, primary, fallback, body_matched=False):
    """One room_search row when `needle` matches the message's id, text, summary or envelope fields."""
    summary = primary.get("summary") or fallback.get("summary") or _mail_body_summary(text)
    sender = primary.get("from") or fallback.get("from")
    recipient = primary.get("to") or fallback.get("to")
    kind = primary.get("kind") or fallback.get("kind")
    slice_id = primary.get("slice") or fallback.get("slice")
    hay = language.folded(" ".join(str(x or "") for x in (mid, text, summary, sender, recipient, kind, slice_id)))
    if not body_matched and needle not in hay:
        return None
    return {
        "id": mid,
        "project": project,
        "state": state,
        "at": at_val,
        "from": sender,
        "to": recipient,
        "kind": kind,
        "slice": slice_id,
        "summary": summary[:200],
    }


def room_search(text, root=None, limit=20):
    """Pending and consumed messages in every registered project that mention `text` (#80, ADMIN-FINDINGS-1)."""
    raw_query = str(text or "").strip()
    if not raw_query:
        raise ValueError("room search requires a non-empty query")
    needle = language.folded(raw_query)
    found = []
    for project, path in recall_roots(root):
        box_name = "agent-mail"
        try:
            doc = project_config_document(path)
            if isinstance(doc.get("config"), dict) and doc["config"].get("mailbox"):
                box_name = str(doc["config"]["mailbox"])
        except Exception:
            pass
        box_dir = os.path.join(path, box_name)
        try:
            pending_files = set(mailbox(path, box_name))
        except Exception:
            pending_files = set()
        try:
            ledger_rows = mail_log(path, limit=None)
        except Exception:
            ledger_rows = []
        written_by_id = {}
        consumed_at = {}
        for row in ledger_rows:
            if not isinstance(row, dict) or not row.get("id"):
                continue
            if row.get("event") == "written":
                written_by_id[row["id"]] = row
            elif row.get("event") == "consumed":
                consumed_at[row["id"]] = row.get("at")
        try:
            store_rows = {row["id"]: row for row in mail_store_rows(path)
                          if isinstance(row, dict) and row.get("event") == "message" and row.get("id")}
        except Exception:
            store_rows = {}
        seen_ids = set()
        for fname in sorted(pending_files):
            fpath = os.path.join(box_dir, fname)
            meta = mail_meta(fpath)
            try:
                with open(fpath, "rb") as fh:
                    raw_text = fh.read(ROOM_SEARCH_MAX_BYTES).decode(UTF8, "replace")
            except OSError:
                raw_text = ""
            body_matched = _file_contains_folded(fpath, needle)
            wrow = written_by_id.get(fname) or store_rows.get(fname) or {}
            try:
                at_val = float(wrow.get("at") or os.path.getmtime(fpath))
            except (OSError, TypeError, ValueError):
                at_val = 0.0
            hit = _room_search_hit(project, fname, "pending", at_val, raw_text, needle, meta, wrow,
                                   body_matched=body_matched)
            if hit:
                found.append(hit)
            seen_ids.add(fname)
        for mid in dict.fromkeys(list(written_by_id) + list(store_rows)):
            if mid in seen_ids:
                continue
            wrow = written_by_id.get(mid) or {}
            srow = store_rows.get(mid) or {}
            body_bytes = message_body(path, mid)
            body_text = body_bytes.decode(UTF8, "replace") if body_bytes is not None else ""
            state = "pending" if mid in pending_files else "consumed"
            at_val = float(wrow.get("at") or srow.get("at") or consumed_at.get(mid) or 0)
            hit = _room_search_hit(project, mid, state, at_val, body_text, needle, wrow, srow)
            if hit:
                found.append(hit)
    found.sort(key=lambda row: (-float(row.get("at") or 0), row.get("project") or "", row.get("id") or ""))
    return found if limit is None else found[:limit]


# ---- the message store syncs to one private repository, never the product's remote (#83) --

def _remote_identity(url):
    """(host, path) a git URL names, alike for its https, ssh and host:path forms; None for a path on this machine."""
    url = (url or "").strip()
    found = re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://(?:[^@/]+@)?([^/:]+)(?::\d+)?/(.+)$", url)
    if not found and _scp_like(url):
        found = re.match(r"^(?:[^@]+@)?([^:]+):(.+)$", url)
    if not found:
        return None
    return found.group(1).lower(), found.group(2).strip("/").lower().removesuffix(".git")    # .GIT too (MAIL-SYNC-3)


def _scp_like(url):
    """Whether git reads `url` as host:path over SSH: a colon before any slash, with or without a user (MAIL-SYNC-2)."""
    colon, slash = url.find(":"), url.find("/")
    return colon > 0 and not 0 <= slash < colon and not (os.name == "nt" and re.match(r"^[A-Za-z]:", url))


def _git_config_entries(root, pattern):
    """(key, value) of every git config entry whose key matches `pattern`, from every file git reads (MAIL-SYNC-4).

    git answers 1 when no key matches; any other failure is no answer, and is not taken for an empty one.
    """
    try:
        result = subprocess.run([git_binary(), "config", "-z", "--get-regexp", pattern], cwd=root,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"cannot read git config: {exc}") from exc
    if result.returncode == 1:
        return []
    if result.returncode:
        raise RuntimeError(f"cannot read git config: {result.stderr.decode(UTF8, 'replace').strip()[:240]}")
    return [tuple(record.partition("\n")[::2]) for record in result.stdout.decode(UTF8, "replace").split("\0")
            if record]


def _git_rewrite(url, entries, rule):
    """(url as git rewrites it, the rule's key, its prefix) by the url.<base>.<rule> entries among `entries`; else None.

    git's alias_url: the longest prefix wins, and of two as long, the one whose base git read first. The
    first entry that matched was taken, and a refusal could name a place git would not push (MAIL-SYNC-6).
    """
    rewrites = {}                                # each base with its prefixes, in the order git first reads it
    for key, value in entries:
        if key.startswith("url.") and key.endswith("." + rule):
            rewrites.setdefault(key[4:key.rindex(".")], []).append((key, value))
    best = None
    for base, rules in rewrites.items():
        for key, prefix in rules:
            if url.startswith(prefix) and (best is None or len(prefix) > len(best[2])):
                best = (base + url[len(prefix):], key, prefix)
    return best


def _git_reads_otherwise(root, url):
    """Why `git push url` would not reach `url` itself, or None (MAIL-SYNC-4).

    git looks a word up as a remote's name, in every config file, before it reads it as a URL, and
    rewrites a URL by url.<base>.insteadOf and, when it pushes, url.<base>.pushInsteadOf: `mailbox`
    was judged a private directory while a pushInsteadOf sent it to another host, a remote's pushurl
    `origin` was pushed to as the remote origin, and a remote kept in ~/.gitconfig, which
    `git remote get-url` does not know, was taken for a directory.
    """
    entries = _git_config_entries(root, r"^(remote\..+\.[^.]+|url\..+\.pushinsteadof)$")
    # What git pushes to is said before what it fetches from: a pushInsteadOf wins over an insteadOf when git
    # pushes, and the refusal named the fetch's rewrite, a place git would not push (MAIL-SYNC-5).
    pushed = _git_rewrite(url, entries, "pushinsteadof")
    if pushed:
        return f"git pushes {url} to {pushed[0]} ({pushed[1]} = {pushed[2]})"
    seen = _git_output(root, "ls-remote", "--get-url", url).decode(UTF8, "replace").strip()

    def spelled(text):                           # a path git prints with its own separators is the same path
        text = text.replace("\\", "/").rstrip("/")
        return text.lower() if os.name == "nt" else text
    if spelled(seen) != spelled(url):
        return f"git reads {url} as {seen}"     # a remote of that name, from any config file, or an insteadOf
    for key, _ in entries:
        if key.startswith("remote.") and key[7:key.rindex(".")] == url:
            return f"{url} is also the name of a remote ({key})"
    return None


def _push_url(root, target):
    """The one URL `git push target` reaches: the push URL of the remote `target` names, else `target` (MAIL-SYNC-3).

    git takes a configured remote's name before a directory of that name, and pushes to its pushurl
    where one is set: `origin` was judged as a directory - private, no host asked, never compared with
    the product's remote - and `git push origin` took the mail to the product. A name is judged, read
    and pushed as the URL it names. A word that begins with `-` is an option to git, not a repository:
    `--upload-pack=<command>` ran the command on every `polyctl doctor`, and it is refused before git sees it.
    The URL is then pushed to and read as itself, so one git would read as another remote or rewrite
    is refused, naming what git reaches (MAIL-SYNC-4).
    """
    if str(target or "").startswith("-"):
        raise RuntimeError(f"{target!r} is an option to git, not a repository")
    try:
        urls = _git_output(root, "remote", "get-url", "--push", "--all", target).decode(UTF8, "replace")
    except RuntimeError:
        urls = target                            # no remote of that name here: git reads it as a URL or a path
    else:
        urls = [url.strip() for url in urls.splitlines() if url.strip()]
        if len(urls) != 1:
            raise RuntimeError(f"the remote {target} pushes to {len(urls)} URLs; name one repository")
        if urls[0].startswith("-"):
            raise RuntimeError(f"the remote {target} names {urls[0]!r}, an option to git, not a repository")
        urls = urls[0]
    why = _git_reads_otherwise(root, urls)
    if why:
        raise RuntimeError(f"{why}; name the repository git reaches")
    return urls


def _github_says_private(url):
    """True or False as GitHub answers for a repository on github.com itself; None for any other host, or no answer.

    The host is the one git reaches: `github.com/<owner>/<repo>` matched anywhere in the URL let GitHub's
    answer for an unrelated repository send mail and governance to another host (MAIL-SYNC-3).
    """
    identity = _remote_identity(url)
    found = identity and identity[0] == "github.com" and re.fullmatch(r"([^/]+)/([^/]+)", identity[1])
    gh = program_path("gh") if found else None          # never one the current directory holds (WINDOWS-NO-CWD-EXEC)
    if not gh:
        return None
    try:
        answer = subprocess.run([gh, "api", f"repos/{found.group(1)}/{found.group(2)}", "--jq", ".private"],
                                capture_output=True, text=True, encoding=UTF8, errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return {"true": True, "false": False}.get(answer.stdout.strip())


def _url_is_private(root, url):
    """True for a local path, or when the host says the repository is private; None when it cannot say (#83).

    A URL is classified as git classifies it (MAIL-SYNC-2): `github.com:owner/repo.git`, an alias
    from ~/.ssh/config and `HTTPS://...` were taken for directories on this machine, and mail was
    pushed with no host asked. A host polyctl cannot ask - an alias, another server - is not confirmed.
    """
    url = url or ""
    if url and not re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", url) and not _scp_like(url):
        return True                              # a directory on this machine publishes nothing
    return _github_says_private(url)


def mail_ref_commit(root):
    """Commit the message store under refs/polyctl/mail, scanned, parented on the last one; returns the commit (#83)."""
    store = os.path.join(root, ".polyctl", "mail")
    ledger = os.path.join(root, ".polyctl", "ledger", "mail-store.jsonl")
    entries = {}
    for directory, _, files in os.walk(store):
        for name in files:
            rel = os.path.relpath(os.path.join(directory, name), root).replace(os.sep, "/")
            with open(os.path.join(root, rel), "rb") as fh:
                data = fh.read()
            if name.endswith(".gz"):
                # A compacted body is scanned as every other record is before it leaves: an agent writes its
                # mail by hand, and a credential in it reached the private copy inside the archive (MAIL-SYNC-2).
                import gzip
                data = gzip.compress(scan_evidence(gzip.decompress(data).decode(UTF8, "replace"))[0].encode(UTF8),
                                     mtime=0)
            else:
                data = scan_evidence(data.decode(UTF8, "replace"))[0].encode(UTF8)
            entries[rel] = data
    if os.path.exists(ledger):
        with open(ledger, encoding=UTF8) as fh:
            entries[".polyctl/ledger/mail-store.jsonl"] = scan_evidence(fh.read())[0].encode(UTF8)
    tree = {}
    for rel, data in sorted(entries.items()):
        blob = subprocess.run([git_binary(), "hash-object", "-w", "--stdin"], cwd=root, input=data,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout.decode().strip()
        node = tree
        parts = rel.split("/")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = blob

    def write(node):
        lines = [f"040000 tree {write(node[name])}\t{name}" if isinstance(node[name], dict)
                 else f"100644 blob {node[name]}\t{name}" for name in sorted(node)]
        return subprocess.run([git_binary(), "mktree"], cwd=root, input=("\n".join(lines) + "\n").encode(UTF8),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout.decode().strip()

    parent = git_text(root, "rev-parse", "--verify", "--quiet", "refs/polyctl/mail")
    tree_id = write(tree)
    if parent and git_text(root, "rev-parse", f"{parent}^{{tree}}") == tree_id:
        return parent
    argv = [git_binary(), "-c", "user.name=polyctl", "-c", "user.email=polyctl@localhost", "commit-tree", tree_id,
            "-m", f"polyctl mail store of {project_key(root)}"]
    if parent:
        argv += ["-p", parent]
    commit = subprocess.run(argv, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            check=True).stdout.decode().strip()
    _git_output(root, "update-ref", "refs/polyctl/mail", commit)
    return commit


def sync_mail(root, cfg):
    """Push the store's ref to the one private repository named in mail.sync_repo, as refs/mail/<project> (#83).

    The product's own remote is never a target, and a repository the host does not
    confirm private is refused, named and logged. Every record is scanned before it
    leaves. Returns (commit, where).
    """
    target = (settings.get(cfg, "mail.sync_repo") or "").strip()
    if not target:
        raise RuntimeError("no mail.sync_repo is named; syncing is opt-in per project")
    target = _push_url(root, target)
    # The product's remote in any of its forms - https and git@ name one repository (MAIL-SYNC-2) - where it
    # fetches and where it pushes (MAIL-SYNC-3), every URL of each: `git push origin` reaches them all (MAIL-SYNC-4).
    origins = {line.strip() for line in (git_text(root, "remote", "get-url", "--all", "origin").splitlines()
                                         + git_text(root, "remote", "get-url", "--push", "--all", "origin").splitlines())}
    # `git remote get-url` knows only the repository's own remotes; an origin kept in ~/.gitconfig is still where
    # `git push origin` goes (MAIL-SYNC-5), as git rewrites it: `product-short` with an insteadOf naming the product
    # was compared as written, and the mail went to the product (MAIL-SYNC-6).
    entries = _git_config_entries(root, r"^(remote\.origin\.(url|pushurl)|url\..+\.(insteadof|pushinsteadof))$")
    for key, value in entries:
        if key in ("remote.origin.url", "remote.origin.pushurl"):
            origins |= {value.strip()} | {rewritten[0].strip() for rewritten in (
                _git_rewrite(value, entries, "insteadof"), _git_rewrite(value, entries, "pushinsteadof")) if rewritten}
    same = any(origin and (target.rstrip("/").removesuffix(".git") == origin.rstrip("/").removesuffix(".git")
                           or _remote_identity(target) is not None and _remote_identity(target) == _remote_identity(origin))
               for origin in origins)
    if same:
        raise RuntimeError("mail.sync_repo is this product's own remote; mail never goes there")
    private = _url_is_private(root, target)
    if private is not True:
        record_notice(root, "mail sync refused", f"{target} was not confirmed private", sent=False, key="mail-sync-refused")
        raise RuntimeError(f"not syncing mail to {target}: the host did not confirm it is private")
    commit = mail_ref_commit(root)
    ref = f"refs/mail/{project_key(root)}"
    _git_output(root, "push", target, f"refs/polyctl/mail:{ref}", timeout=300)
    return commit, f"{target} {ref}"


def mail_sync_state(root, cfg):
    """(local, remote commit or None, problem or None) for `polyctl doctor` (#83).

    `local` is the last synced commit while the store is as it synced, and "unsynced" once its
    ledger has moved past the copy in that commit: only `polyctl mail sync` moves the ref, so mail
    stored since, or a store never synced, read as up to date (MAIL-SYNC-2). Read, never written:
    the doctor commits nothing. A target that cannot be read is named, not taken for one behind.
    """
    target = (settings.get(cfg, "mail.sync_repo") or "").strip()
    if not target:
        return None
    synced = git_text(root, "rev-parse", "--verify", "--quiet", "refs/polyctl/mail") or None
    try:
        with open(os.path.join(root, ".polyctl", "ledger", "mail-store.jsonl"), encoding=UTF8) as fh:
            now = scan_evidence(fh.read())[0]
    except OSError:
        now = None
    copy = None
    if synced and now is not None:
        try:
            copy = _git_output(root, "show", "refs/polyctl/mail:.polyctl/ledger/mail-store.jsonl").decode(UTF8, "replace")
        except RuntimeError:
            copy = None
    local = synced if now is None or copy == now else "unsynced"
    try:
        target = _push_url(root, target)         # read where a sync would push (MAIL-SYNC-3)
    except RuntimeError as exc:
        return local, None, f"mail.sync_repo cannot be synced to: {exc}"
    try:
        remote = (_git_output(root, "ls-remote", target, f"refs/mail/{project_key(root)}", timeout=60)
                  .decode(UTF8, "replace").split() or [None])[0]
    except RuntimeError as exc:
        return local, None, f"{target} cannot be read ({' '.join(str(exc).split())})"
    problem = None if _url_is_private(root, target) is True else f"{target} could not be verified private"
    return local, remote, problem


def mail_ledger_append(root, row):
    d = os.path.join(root, ".polyctl", "ledger")
    try:
        os.makedirs(d, exist_ok=True)
        row = dict(row)
        row.setdefault("at", int(time.time()))
        with open(os.path.join(d, "mail.jsonl"), "a", encoding=UTF8) as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def mail_log(root, limit=200):
    p = os.path.join(root, ".polyctl", "ledger", "mail.jsonl")
    if not os.path.exists(p):
        return []
    rows = []
    for line in open(p, errors="replace", encoding=UTF8):
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass
    return rows if limit is None else rows[-limit:]


def reconcile_mail_ledger(root, cfg):
    """Mail the ledger saw written and the mailbox no longer has was consumed.

    The architect and the implementer delete by hand; nothing hooks `rm`. So
    the watchdog closes the loop each cycle: an open id that is not on disk gets
    a `consumed` row, timed now — a lower bound on when it was read. A mailbox that
    is refused says nothing about its mail, so nothing is recorded then (FAB-1600).
    """
    if mail_store_mode(root) == "append-only":
        # Nothing is consumed by vanishing: take new mail in, and put the view back in line (#80).
        ingest_mail(root, cfg)
        sync_mail_view(root, cfg)
        return []
    from .storage import _tree_stat
    rows = mail_log(root, 5000)
    open_ids = {}
    for r in rows:
        if r.get("event") == "written":
            open_ids[r["id"]] = r
        elif r.get("event") == "consumed":
            open_ids.pop(r["id"], None)
    closed = []
    with held_mailbox(root, cfg) as box:
        for mid, r in open_ids.items():
            if box is not None:
                try:
                    _tree_stat(box, mid)
                    continue                           # it still waits
                except OSError:
                    pass
            mail_ledger_append(root, {"event": "consumed", "id": mid, "kind": r.get("kind"),
                                      "from": r.get("from"), "to": r.get("to"),
                                      "stood_s": int(time.time()) - int(r.get("at") or time.time())})
            closed.append(mid)
    return closed


def mail_search(root, text, limit=50):
    """Ledger rows and live files whose id, summary or body mention `text`."""
    t = language.folded(text)
    out, seen = [], set()
    for r in reversed(mail_log(root, 5000)):
        if r.get("event") != "written":
            continue
        hay = language.folded(" ".join(str(r.get(k) or "") for k in ("id", "summary", "kind", "slice")))
        if t in hay and r["id"] not in seen:
            seen.add(r["id"])
            out.append(r)
        if len(out) >= limit:
            return out
    return out
