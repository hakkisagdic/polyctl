"""Authority: verify, merge checks, commit-ok, the project marker, commit and commit-check.

A part of src/polyctl/cli.py (#44): moved out byte for byte and run in its namespace by `_part`,
where it stood; it is not importable on its own.
"""


def _scheduled_path():
    """The PATH a scheduled job runs with, fixed when the job is installed.

    launchd starts jobs with /usr/bin:/bin:/usr/sbin:/sbin, which does not reach
    ~/.local/bin, where kiro-cli, polyctl and the watchdog live; the credit sampler ran
    blind for its whole life because of it. A user systemd's own PATH does not reach
    it either. Take the watchdog's child PATH, keep directories that exist, and drop
    per-shell version-manager directories that disappear when the shell that created
    them exits.
    """
    from .watchdog import child_path
    seen, keep = set(), []
    for d in child_path().split(os.pathsep):
        if not d or d in seen or "fnm_multishells" in d or not os.path.isdir(d):
            continue
        seen.add(d)
        keep.append(d)
    return os.pathsep.join(keep)


def _plist_text(value):
    """A value as the text of a plist's <string>: a path holding `&` or `<` broke the file, and launchd refused it."""
    from xml.sax.saxutils import escape
    return escape(str(value))


def _plist_words(argv):
    """An argument vector as the <string> elements of a plist's <array>."""
    return "".join(f"<string>{_plist_text(word)}</string>" for word in argv)


def _launchd_path():
    """The PATH a launchd job runs with, escaped as the text of a plist's <string>."""
    return _plist_text(_scheduled_path())


def _launchctl(*args, merge=False):
    """(what `launchctl <args>` printed, its exit status), asked without a shell.

    Through a shell the user's id came from `$(id -u)`, and the label and the plist path
    were shell text: a project directory named with a space, a `*` or a `;` reached
    launchctl as other words, or ran as a command. Its standard error is discarded, as the
    shell discarded it, unless `merge` keeps it in the answer as `2>&1` did.
    """
    return A._run_program(["launchctl", *args], stderr=subprocess.STDOUT if merge else subprocess.DEVNULL)


def _launchd_domain(label=None):
    """The user's launchd domain, `gui/<uid>`, or one job's target in it."""
    return f"gui/{os.getuid()}" + (f"/{label}" if label else "")


def _launchd_listed(label):
    """The lines of `launchctl list` that name `label`, as `launchctl list | grep <label>` printed them.

    Matched as text rather than as grep's pattern, which a `.` in every label already
    widened and a `*` or `[` in a project's name turned into one that matched nothing.
    """
    return "\n".join(line for line in _launchctl("list")[0].split("\n") if label in line).strip()


# Every launchd label polyctl gives a job starts with this; `polyctl uninstall` takes the namespace whole.
LAUNCHD_NAMESPACE = "com.polyctl."


def _launchd_label(job, key):
    """The launchd label of one job polyctl schedules for a project: `watchdog`, `doctor` or `telegram`."""
    return f"{LAUNCHD_NAMESPACE}{job}.{key.lower()}"


def _launchd_plist(label):
    return os.path.join(A.HOME, "Library", "LaunchAgents", label + ".plist")


def _launchd_loaded(label):
    """Whether `launchctl list` names exactly this label: True or False, else why launchd cannot be asked.

    `_launchd_listed` reads the listing as grep did, and the watchdog label of a project
    called `proj` is inside the one of `proj-api`: a removal checks the label itself. A
    listing launchctl did not give - it could not be run, or it failed - named no label, and
    `polyctl remove` read that as the job gone and took the state of a project it ran on against
    (LEADS-INSTALL).
    """
    said, status = _launchctl("list")
    if status != 0:
        return "launchctl could not be run" if status is None else f"launchctl list exited {status}"
    return any(line.rsplit("\t", 1)[-1].strip() == label for line in said.split("\n"))


def _launchd_schedule(label, text):
    """Write one job's plist and load it; None once launchd holds this one, else why it does not (FAB-851).

    bootout is asynchronous: a bootstrap issued before the old job is fully gone fails with
    "5: Input/output error" and leaves nothing loaded - a reinstall that silently uninstalled. So a
    bootstrap that failed is tried again once the label had time to clear, and only one that
    launchctl says it did counts: the label may still be listed for the job on its way out, or for one
    bootout could not remove, which goes on running what it was installed with.
    """
    plist = _launchd_plist(label)
    os.makedirs(os.path.dirname(plist), exist_ok=True)
    with open(plist, "w", encoding=UTF8) as fh:         # closed before launchd is asked to read it
        fh.write(text)
    _launchctl("bootout", _launchd_domain(label))
    for attempt in range(5):
        if _launchd_loaded(label) is True:
            time.sleep(1)
        said, status = _launchctl("bootstrap", _launchd_domain(), plist, merge=True)
        if status is None:
            return "launchctl could not be run"
        if status == 0:
            held = _launchd_loaded(label)
            return None if held is True else (held or said.strip()[:120]
                                              or "launchctl reported no error, and does not list it")
        if attempt < 4:
            time.sleep(1 + attempt)
    return said.strip()[:120] or f"launchctl bootstrap exited {status}"


def _launchd_not_loaded(label, problem):
    """Say that a job is not running, and the command that loads it."""
    import shlex
    print(f"{C['red']}NOT LOADED{C['reset']} {label}: {problem} — run: launchctl bootstrap gui/$(id -u) "
          f"{shlex.quote(_launchd_plist(label))}")


PLIST_CMD = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{label}</string>
  <key>ProgramArguments</key><array>{args}</array>
  <key>StartInterval</key><integer>{interval}</integer>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>{path}</string></dict>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>{log}</string>
  <key>StandardErrorPath</key><string>{log}</string>
</dict></plist>
"""

PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{label}</string>
  <key>ProgramArguments</key>
  <array>{python_arg}<string>{script}</string>
    <string>--root</string><string>{root}</string>
    <string>--idle-minutes</string><string>{idle}</string></array>
  <key>StartInterval</key><integer>{interval}</integer>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>{path}</string></dict>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>{log}</string>
  <key>StandardErrorPath</key><string>{log}</string>
</dict></plist>
"""


def _judge_gate(g, out, code):
    """(passed, detail, counts) for one gate's output and exit code, as `polyctl verify` judges it."""
    counts = None

    if g.get("expect") == "empty":
        # What it prints decides, and it counts only where the command exited 0, or with a code the gate declares
        # in `ok_exit` - grep and git grep exit 1 for finding nothing, so a sweep with them declares [0, 1]. No code
        # is taken for an answer unsaid: grep exits 2 for an error, and `grep -R '[' src 2>/dev/null` printed
        # nothing, measured nothing and passed, as did a program whose silent 1 is its failure (LEADS-GATE).
        answered = _gate_ok_exits(g)
        ran = isinstance(code, int) and not isinstance(code, bool) and code in answered
        passed = ran and not out.strip()
        detail = ("clean" if passed else " ".join(out.split())[:120] if out.strip()
                  else f"exit {code} and nothing printed: the command failed rather than found nothing (a sweep "
                       f"counts on {', '.join(map(str, sorted(answered)))}; a program that answers otherwise is "
                       "declared with ok_exit)")
    else:
        # The exit code decides; counts come only from the runner's closing
        # summary, never from the first match in output the implementer controls (#70).
        passed = code == 0
        counts = A.gate_counts(out, g.get("summary"))
        if counts:
            p_, f_ = counts
            detail = f"{p_}/{p_ + f_}"
            passed = passed and f_ == 0
            # Exit zero is not proof that anything ran. A test runner whose
            # worker pool fails can collect zero tests and exit 0, and the
            # gate stays green having measured nothing — the second pilot's
            # agent found vitest doing exactly that. A gate that declares
            # `min_tests` must see at least that many actually execute.
            need = int(g.get("min_tests", 0) or 0)
            if need and (p_ + f_) < need:
                passed = False
                detail += f" — only {p_ + f_} ran, {need} required"
        elif g.get("min_tests"):
            passed = False
            detail = (f"exit {code}, but the runner's closing summary was not found "
                      f"and min_tests={g['min_tests']}")
        else:
            detail = f"exit {code}"
    return passed, detail, counts


def _gate_ok_exits(g):
    """The exit codes an `expect: empty` gate's command answers with when it found nothing: 0, and the ones the gate
    declares in `ok_exit` (LEADS-GATE)."""
    declared = g.get("ok_exit")
    return {0} | (set(declared) if isinstance(declared, list) else set())


def _run_gate(cfg, g, cwd):
    """(what one gate printed, its exit code): its command line run in `cwd`, as `polyctl verify` and `polyctl merge-check` run it.

    In Windows' own cmd.exe, never one found in the current directory (WINDOWS-NO-CWD-EXEC); what that
    shell runs is the project's, as on POSIX. It leads a process group of its own, so a timeout stops
    it with whatever it started (A.run_as_group): a gate's shell was killed alone and its test workers
    ran on, loading the machine after the run had let go of the lock they ran under (LEADS-GATE). A
    SIGTERM or SIGHUP sent to polyctl stops the gate as Ctrl-C does, since its group hears neither.
    """
    timeout = g.get("timeout") or S.get(cfg, "gates.default_timeout")
    saved = A._hear_stop_signals()
    try:
        # One pipe keeps a stderr summary before the stdout summary written after it (TRIAGE-2-LOW).
        ran = A.run_as_group(g["run"], timeout, shell=True, cwd=cwd, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True,
                             encoding=UTF8, errors="replace", executable=A.shell_program())
    except subprocess.TimeoutExpired as expired:
        left, unasked = getattr(expired, "left", None), getattr(expired, "unasked", None)
        return ("timed out" + (f"; {len(left)} process(es) it started still run after it was stopped: {left} - "
                               "stop them by hand" if left else "")
                + (f"; {unasked} - look for them and stop them by hand" if unasked else ""), 124)
    except OSError as exc:
        # A command line the system cannot start - one past ARG_MAX, a shell that is gone - is the gate's failure,
        # recorded as its answer, where it raised once the machine lock was held (LEADS-GATE-RUNS).
        return f"could not start: {' '.join(str(exc).split())[:200]}", 127
    finally:
        A._restore_signals(saved)
    return ran.stdout or "", ran.returncode


def _profile_gates(spec, profile, cfg=None):
    """(the names of the gates `profile` runs, why .polyctl/gates.json cannot run them); ([], None) for a profile it does not
    declare (LEADS-GATE).

    The file is the implementer's to write, and every shape a run reads is checked before the machine
    lock is taken: a file that was not an object, a profile that was not a list of names, a gate it
    named that was not there or had no command, a timeout that was not a number - each raised in the
    middle of `polyctl verify`, once the lock was held, where it is now one line and exit 2.
    """
    if not isinstance(spec, dict):
        return [], "it is not a JSON object"
    profiles, gates = spec.get("profiles", {}), spec.get("gates", {})
    if not isinstance(profiles, dict) or not isinstance(gates, dict):
        return [], "its profiles and gates are not both JSON objects"
    if not isinstance(profile, str):
        return [], f"its default_profile {profile!r} is not a name"
    if profile not in profiles:
        return [], None
    names = profiles[profile]
    # A profile that is there is a list of names, an empty one too: `""` read as no profile at all (LEADS-GATE).
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        return [], f"profile {profile} is not a list of gate names"
    for name in names:
        why = _gate_shape_problem(gates.get(name))
        if why:
            return [], f"profile {profile} runs gate {name}, and {why}"
    untimed = next((name for name in names if gates[name].get("timeout") is None), None)
    if untimed is not None and cfg is not None:
        # The default a gate with no timeout runs under is held to what a gate's own is held to: one past a week was
        # passed over for 600 seconds, where the gates file is refused (LEADS-GATE).
        unusable = S.resolve(cfg, "gates.default_timeout")[2]
        if unusable:
            return [], f"profile {profile} runs gate {untimed} with no timeout of its own, and {unusable}"
    return names, None


def _gate_shape_problem(g):
    """Why one gate's definition is not one a run reads, or None (LEADS-GATE)."""
    if g is None:
        return "no gate defines it"
    if not isinstance(g, dict):
        return "it is not a JSON object"
    if not isinstance(g.get("run"), str) or not g["run"].strip():
        return "it has no command in run"
    if "\x00" in g["run"]:
        return "its command holds a NUL character, which no command line can carry"
    timeout = g.get("timeout")
    if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                                or not 0 < timeout <= S.GATE_TIMEOUT_MAX):
        # Zero was taken, then read as no timeout at all and replaced by the default; 1e308 was taken, then
        # overflowed the wait once the machine lock was held (LEADS-GATE).
        return "its timeout is not a number of seconds above zero and at most a week"
    ok_exit = g.get("ok_exit")
    if ok_exit is not None and not (isinstance(ok_exit, list) and ok_exit and all(
            isinstance(code, int) and not isinstance(code, bool) and 0 <= code <= 125 for code in ok_exit)):
        return "its ok_exit is not a list of the exit codes 0 to 125 its command answers with"
    for key in ("expect", "summary"):
        if g.get(key) is not None and not isinstance(g[key], str):
            return f"its {key} is not text"
    if g.get("summary") is not None:
        # A missing group used to invent a zero count; refuse it before running (TRIAGE-2-LOW).
        import re
        try:
            groups = re.compile(g["summary"]).groupindex
        except re.error:
            return "its summary is not a valid regex; use named pass and fail groups"
        if not {"pass", "fail"} <= set(groups):
            return "its summary must have both named pass and fail groups"
    if g.get("serialise") is not None and not isinstance(g["serialise"], bool):
        return "its serialise is not true or false"
    min_tests = g.get("min_tests")
    # A whole number of tests or nothing: `[]` and `""` read as zero and the gate passed without its floor, and
    # 1e309 read as infinity, which no int holds (LEADS-GATE).
    if min_tests is not None and (isinstance(min_tests, bool) or not isinstance(min_tests, int) or min_tests < 0):
        return "its min_tests is not a whole number of tests"
    return None


def _gates_are_light(spec, names):
    """Whether every gate in `names` is marked `"serialise": false`; a gate with no key counts as serialised."""
    gates = spec.get("gates") if isinstance(spec, dict) else None
    return bool(names) and isinstance(gates, dict) and all(
        isinstance(gates.get(name), dict) and gates[name].get("serialise") is False for name in names)


def _take_lock_for_gates(cfg, wait, spec, names):
    """(release, held): the machine gate lock for these gates, or no lock at all when every one is light.

    release is None when the lock stayed busy. held is whether the run holds the machine lock (a run under its
    own holder's lock counts as holding it)."""
    if _gates_are_light(spec, names):
        return (lambda: None), False
    release = _take_gate_lock(cfg, wait)
    return release, release is not None


def _take_gate_lock(cfg, wait):
    """Take the machine gate lock for one run of the gates: the call that lets it go, or None if it stayed busy.

    The lock is taken first and looked at only when the take fails. A look and then a take were
    two steps, and two runs that looked at the same moment both found it free; the one whose take
    failed ran its suite beside the other's all the same. A holder is waited for whatever project
    it runs for: a `polyctl lock -- <suite>` in this checkout is as much a second suite as another
    project's gates, and only another project's used to be waited for (GATE-LOCK-SAME-ROOT).

    The one holder not waited for is the run's own: this process, or a process that started it,
    as `polyctl lock -- polyctl verify` starts its verify. That holder is waiting for this run to finish, so
    waiting for it could end only in a refusal; the run goes ahead inside its lock and leaves the
    letting go to it. Nothing in polyctl holds the lock while it starts a verify - the review runner and
    the MCP server take none, and `polyctl commit-ok --verify` and `polyctl prove` hold none when they call
    one - so each of those runs takes the lock like any other.

    Once it holds the lock, the run reads the machine and waits up to `wait` seconds more while its
    memory, paging or disk is past its limit, keeping the lock - a run waiting for it would find the
    same machine; a machine still short then has the lock let go, and no suite starts (MACHINE-PRESSURE).
    Under its own holder's lock it reads nothing: the holder read the machine when it took the lock,
    and what loads the machine now is the holder's own work.
    """
    root = cfg["root"]
    if A.acquire_gate_lock(root, 0):
        return _room_under_the_lock(cfg, wait)
    holder = A.gate_lock_holder()
    ours, unread = A.ancestry(holder.get("pid")) if holder else (False, None)
    if ours:
        return lambda: None                      # its holder lets it go, after this run has finished
    if ours is None:
        # A walk that could not read a parent cannot tell its own holder from another run's; it says so
        # before it waits, as for any holder, where it used to wait without a word (ANCESTOR-WINDOWS).
        print(f"{C['yellow']}cannot tell whether pid {holder.get('pid')} started this run{C['reset']}: "
              f"this platform did not say which process started pid {unread}", flush=True)
    if not holder:                               # a lock polyctl cannot read, or one let go since the take
        who, detail = "the machine lock is taken", A.GATE_LOCK
    elif holder.get("root") == root:
        who, detail = "another run in this project holds the machine lock", \
            f"pid {holder.get('pid')}, {holder['minutes']}m"
    else:
        who, detail = f"{os.path.basename(holder.get('root') or 'another project')} is running its gates", \
            f"{holder['minutes']}m"
    print(f"{C['yellow']}{who}{C['reset']} {C['dim']}({detail}){C['reset']} — waiting up to {wait}s so two "
          f"suites do not fight for one machine", flush=True)
    if A.acquire_gate_lock(root, wait):
        return _room_under_the_lock(cfg, wait)
    print(f"{C['red']}still busy; not starting a second suite{C['reset']}")
    return None


def _room_under_the_lock(cfg, wait):
    """The call that lets the gate lock go once the machine has room for the gates it is held for, or None, the lock
    let go, when the machine stays short (MACHINE-PRESSURE)."""
    room = False
    try:
        room = _machine_has_room(cfg, wait, "the gates")
    finally:
        if not room:                             # short, or stopped while it waited
            A.release_gate_lock()
    return A.release_gate_lock if room else None


def _machine_has_room(cfg, wait, what):
    """Whether the machine has room for `what`, after waiting up to `wait` seconds while it is short; a refusal is
    printed, and the caller exits 2 on it as on a lock that stayed busy (MACHINE-PRESSURE)."""
    from . import pressure
    refused = pressure.wait_for_room(cfg, wait, what)
    if refused:
        print(f"{C['red']}{refused}{C['reset']}", flush=True)
    return refused is None


def cmd_merge_check(cfg, args):
    """Run a profile's gates on the result of a merge before it is made, and record the run (#39).

    2026-09-07: four branches, each green on its own, were merged and main went
    red - one changed a signature another still called. Hosted CI runs only when
    dispatched by hand, so nothing caught it but a suite run afterwards. The merge
    result is computed by git, checked out into a temporary worktree and gated
    there; the record names both parents and the merged tree, so it vouches for
    exactly that merge and no later one.
    """
    import shutil
    import tempfile
    root = cfg["root"]
    into = A.git_text(root, "rev-parse", "--verify", "--quiet", f"{args.into}^{{commit}}")
    branch = A.git_text(root, "rev-parse", "--verify", "--quiet", f"{args.branch}^{{commit}}")
    if not into or not branch:
        print(f"{C['red']}cannot resolve {args.branch if into else args.into} to a commit{C['reset']}")
        return 2
    try:
        tree, conflict = A.merge_result_tree(root, into, branch)
    except RuntimeError as exc:
        print(f"{C['red']}{exc}{C['reset']}")
        return 2
    row = {"id": f"MC-{A.unique_ms()}", "at": int(time.time()), "into": into, "branch": branch,
           "tree": tree, "profile": args.profile, "gates_digest": None, "measured_by": A.measured_by()}
    if conflict:
        row.update(passed=False, gates=[], conflict=conflict)
        A.record_merge_check(root, row)
        print(f"{C['red']}{C['b']}CONFLICT{C['reset']}  {conflict}  {C['dim']}recorded as {row['id']}{C['reset']}")
        return 1
    try:
        spec = json.loads(A._git_output(root, "show", f"{tree}:.polyctl/gates.json"))
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"{C['red']}no usable .polyctl/gates.json{C['reset']}: {exc}")
        return 2
    declared = spec if isinstance(spec, dict) else {}
    profiles = declared.get("profiles") if isinstance(declared.get("profiles"), dict) else {}
    profile = args.profile or ("full" if "full" in profiles else declared.get("default_profile", "quick"))
    names, problem = _profile_gates(spec, profile, cfg)
    if problem:
        print(f"{C['red']}no usable .polyctl/gates.json{C['reset']}: {problem}")
        return 2
    if not names:
        print(f"unknown profile {profile}; have: {', '.join(profiles)}")
        return 2
    row.update(profile=profile, gates_digest=A.gate_definitions_digest_of(spec, profile))
    release, holds_lock = _take_lock_for_gates(cfg, args.wait, spec, names)
    if release is None:
        return 2
    row["machine_lock"] = holds_lock
    scratch = tempfile.mkdtemp(prefix="polyctl-merge-check-")
    result_dir = os.path.join(scratch, "result")
    links, results, ok = [], [], True
    made = False
    try:
        added = subprocess.run([A.git_binary(), "worktree", "add", "--detach", "--quiet", result_dir, into],
                               cwd=root, capture_output=True)
        made = added.returncode == 0 or os.path.lexists(os.path.join(result_dir, ".git"))
        checked_out = added.returncode == 0 and subprocess.run(
            [A.git_binary(), "read-tree", "-u", "--reset", tree], cwd=result_dir, capture_output=True).returncode == 0
        if not checked_out:
            print(f"{C['red']}could not check out the merge result{C['reset']}: "
                  f"{added.stderr.decode(UTF8, 'replace').strip()}")
            return 2
        # Dependencies are installed per checkout, not tracked; the result borrows the project's.
        for name in S.get(cfg, "merge.link_paths"):
            source, target = os.path.join(root, name), os.path.join(result_dir, name)
            if os.path.exists(source) and not os.path.lexists(target):
                try:
                    os.symlink(source, target)
                    links.append(target)
                except OSError:
                    pass
        print(f"{C['b']}merge {args.branch} ({branch[:12]}) into {args.into} ({into[:12]}){C['reset']}  "
              f"{C['dim']}result tree {tree[:12]}, profile {profile}{C['reset']}")
        for name in names:
            g = spec["gates"][name]
            print(f"{C['dim']}▶ {name}{C['reset']}  {g['run']}")
            started = time.time()
            out, code = _run_gate(cfg, g, result_dir)
            passed, detail, counts = _judge_gate(g, out, code)
            ok = ok and passed
            print(f"  {C['green'] + 'pass' if passed else C['red'] + 'FAIL'}{C['reset']}  {detail}")
            results.append({"name": name, "passed": passed, "detail": detail, "exit": code,
                            "seconds": int(time.time() - started), "run": g["run"],
                            "summary": None if g.get("expect") == "empty"
                            else A.gate_summary_line(out, g.get("summary")),
                            "counts": {"pass": counts[0], "fail": counts[1]} if counts else None})
    finally:
        for link in links:
            try:
                os.unlink(link)
            except OSError:
                pass
        try:
            cleanup_steps = (("remove", "--force", result_dir), ("prune",)) if made else ()
            if not made:
                shutil.rmtree(scratch, ignore_errors=True)
            for cleanup_args in cleanup_steps:
                try:
                    A._git_worktree_cleanup(root, *cleanup_args)
                except A.WorktreeCleanupRefused:
                    raise
                except RuntimeError as exc:
                    print(f"{C['yellow']}worktree cleanup incomplete{C['reset']}: "
                          f"{' '.join(str(exc).split())}; inspect the worktree administration and retry cleanup")
                if cleanup_args[0] == "remove":
                    shutil.rmtree(scratch, ignore_errors=True)
        except A.WorktreeCleanupRefused as exc:
            ok = False
            print(f"{C['red']}worktree cleanup failed{C['reset']}: {exc}")
        finally:
            release()
    row.update(passed=ok, gates=results, conflict=None)
    A.record_merge_check(root, row)
    print(f"\n{C['b']}{'PASS' if ok else 'FAIL'}{C['reset']}  recorded as {row['id']}; it vouches for a merge of "
          f"these two parents whose tree is {tree[:12]}")
    return 0 if ok else 1


def _rerun_waived_gates(cfg, root, item, wait=None):
    """(passed, ran_names, detail) from re-running a gates waiver's waived gates on its landed commit (WAIVE-GATES)."""
    import shutil
    import tempfile
    end = item["end"]
    profile = item.get("profile")
    expected_digest = item.get("gates_digest")
    ver_id = item.get("verification") or "the grant's verification"
    if not isinstance(profile, str) or not profile or not isinstance(expected_digest, str) or not expected_digest:
        return False, [], f"{ver_id} has no recorded gate definitions digest"
    candidates, read_error = [], None
    try:
        candidates.append(json.loads(A._git_output(root, "show", f"{end}:.polyctl/gates.json")))
    except (OSError, ValueError, RuntimeError):
        pass
    try:
        with open(os.path.join(root, ".polyctl", "gates.json"), encoding=UTF8) as fh:
            candidates.append(json.load(fh))
    except (OSError, ValueError) as exc:
        read_error = exc
    dicts = [c for c in candidates if isinstance(c, dict)]
    if not dicts:
        return False, [], f"no usable .polyctl/gates.json: {read_error or 'not a JSON object'}"
    # The definitions catch-up runs must match the verification the grant stood on, so rewriting an
    # untracked .polyctl/gates.json after landing cannot close a gates waiver on weaker gates (WAIVE-GATES).
    spec = next((c for c in dicts if A.gate_definitions_digest_of(c, profile) == expected_digest), None)
    if spec is None:
        return False, [], (f"gate definitions for profile {profile} changed since {ver_id} — "
                           f"restore .polyctl/gates.json to match {ver_id}")
    profile_gates, problem = _profile_gates(spec, profile, cfg)
    if problem or not profile_gates:
        return False, [], problem or f"unknown profile {profile}"
    gates = spec["gates"]
    names = list(item.get("waived_gates") or item["waiver"].get("gates") or [])
    if not names:
        names = list(profile_gates)
    else:
        outside = [name for name in names if name not in profile_gates]
        if outside:
            return False, [], f"gate {', '.join(outside)} is not in profile {profile}"
    lock_wait = S.get(cfg, "gates.default_timeout") if wait is None else wait
    release, _ = _take_lock_for_gates(cfg, lock_wait, spec, names)
    if release is None:
        return False, names, "machine gate lock stayed busy"
    scratch = tempfile.mkdtemp(prefix="polyctl-catchup-gates-")
    result_dir = os.path.join(scratch, "result")
    links, failed_names = [], []
    made = False
    try:
        added = subprocess.run([A.git_binary(), "worktree", "add", "--detach", "--quiet", result_dir, end],
                               cwd=root, capture_output=True)
        made = added.returncode == 0 or os.path.lexists(os.path.join(result_dir, ".git"))
        if added.returncode != 0:
            return False, names, (f"could not check out {end[:12]}: "
                                  f"{added.stderr.decode(UTF8, 'replace').strip()}")
        for name in S.get(cfg, "merge.link_paths"):
            source, target = os.path.join(root, name), os.path.join(result_dir, name)
            if os.path.exists(source) and not os.path.lexists(target):
                try:
                    os.symlink(source, target)
                    links.append(target)
                except OSError:
                    pass
        for name in names:
            g = gates[name]
            print(f"    {C['dim']}▶ {name}{C['reset']}  {g['run']}")
            out, code = _run_gate(cfg, g, result_dir)
            passed, detail, _ = _judge_gate(g, out, code)
            print(f"      {C['green'] + 'pass' if passed else C['red'] + 'FAIL'}{C['reset']}  {detail}")
            if not passed:
                failed_names.append(f"{name} ({detail})")
    finally:
        for link in links:
            try:
                os.unlink(link)
            except OSError:
                pass
        try:
            cleanup_steps = (("remove", "--force", result_dir), ("prune",)) if made else ()
            if not made:
                shutil.rmtree(scratch, ignore_errors=True)
            for cleanup_args in cleanup_steps:
                try:
                    A._git_worktree_cleanup(root, *cleanup_args)
                except A.WorktreeCleanupRefused as exc:
                    failed_names.append(f"worktree cleanup failed: {exc}")
                except RuntimeError:
                    pass
                if cleanup_args[0] == "remove":
                    shutil.rmtree(scratch, ignore_errors=True)
        finally:
            release()
    if failed_names:
        return False, names, ", ".join(failed_names)
    return True, names, None


def _cmd_verify_bare(cfg, args):
    """Run the project's declared gates ourselves and record what we measured.

    The whole point of a second agent is not needing to trust the first one's
    report, so this executes the commands and writes the numbers to the ledger.
    Commit authority is later granted against this record, not against a claim.

    The machine lock is taken once the gates to run are known (VERIFY-LOCK-LATE): a project that
    declares none, or a profile it does not have, is told so at once instead of after a wait for
    another project's suite, as `polyctl merge-check` already did. The candidate is read inside the lock,
    so a change to the index during the wait is not read as one made while the gates ran.
    """
    import json as _json
    root = cfg["root"]
    _urgent_banner(cfg)
    gates_file = os.path.join(root, ".polyctl", "gates.json")
    if not os.path.exists(gates_file):
        print(f"{C['yellow']}No .polyctl/gates.json — nothing declared to verify.{C['reset']}")
        print(f"{C['dim']}See docs/gates.md for the shape.{C['reset']}")
        return 1
    try:
        with open(gates_file, encoding=UTF8) as fh:
            spec = _json.load(fh)
    except (OSError, ValueError) as exc:
        # Said in one line before the lock is taken, as `polyctl merge-check` says it, where it raised (LEADS-GATE).
        print(f"{C['red']}no usable .polyctl/gates.json{C['reset']}: {exc}")
        return 2
    declared = spec if isinstance(spec, dict) else {}
    try:
        work_profile = A.active_work_profile(cfg)
    except ValueError as exc:
        print(f"verification refused: {exc}")
        return 2
    selected = work_profile["verify"]
    profile = args.profile or (declared.get("default_profile", "quick") if selected == "default" else selected)
    if selected != "default" and profile != selected:
        print(f"work type {work_profile['type']} requires profile {selected}; run polyctl verify")
        return 2
    names, problem = _profile_gates(spec, profile, cfg)
    if problem:
        print(f"{C['red']}no usable .polyctl/gates.json{C['reset']}: {problem}")
        return 2
    if work_profile["spec"] and "spec" not in names:
        print("spec checks are required; add a spec gate to this verification profile in .polyctl/gates.json")
        return 2
    if not names:
        profiles = declared.get("profiles")
        print(f"unknown profile {profile}; have: {', '.join(profiles if isinstance(profiles, dict) else [])}")
        return 1
    # The record names what ran, so a later edit to gates.json cannot inherit
    # this result (#61).
    gates_digest = A.gate_definitions_digest_of(spec, profile)
    # Isolation is judged by the paths these gates read, from this reading of the file: read again after the
    # wait for the lock, inputs narrowed meanwhile and put back after the run hid a file a gate read (TRIAGE-HIGHS).
    inputs = A.gate_inputs_of(spec)
    release, holds_lock = _take_lock_for_gates(cfg, args.wait, spec, names)
    if release is None:
        return 2

    try:
        candidate_before = A.index_candidate(root)
        candidate_issues_before = A.candidate_worktree_issues(root, cfg, candidate_before, inputs=inputs)
    except RuntimeError as exc:
        release()
        print(f"{C['red']}{exc}{C['reset']}")
        return 2
    candidate_messages = A.candidate_issue_messages(candidate_issues_before)
    results, ok = [], not candidate_messages
    if candidate_messages:
        detail = "; ".join(candidate_messages)
        print(f"{C['red']}FAIL{C['reset']}  staged candidate is not isolated: {detail}")
        results.append({"name": "candidate-isolation", "passed": False,
                        "detail": detail, "exit": 1, "seconds": 0})

    for name in names:
        g = spec["gates"][name]
        print(f"{C['dim']}▶ {name}{C['reset']}  {g['run']}")
        started = time.time()
        out, code = _run_gate(cfg, g, root)
        took = int(time.time() - started)
        passed, detail, counts = _judge_gate(g, out, code)
        ok = ok and passed
        mark = f"{C['green']}pass{C['reset']}" if passed else f"{C['red']}FAIL{C['reset']}"
        print(f"  {mark}  {detail}  {C['dim']}{took}s{C['reset']}")
        if not passed:
            tail = " ".join(out.strip().split("\n")[-4:])[:400]
            print(f"  {C['dim']}{tail}{C['reset']}")
        results.append({"name": name, "passed": passed, "detail": detail,
                        "exit": code, "seconds": took, "run": g["run"],
                        # The runner's own closing line, for reports to quote (#6).
                        "summary": None if g.get("expect") == "empty"
                        else A.gate_summary_line(out, g.get("summary")),
                        "counts": None if g.get("expect") == "empty" or not counts
                        else {"pass": counts[0], "fail": counts[1]}})

    try:
        candidate_after = A.index_candidate(root)
        candidate_issues_after = A.candidate_worktree_issues(root, cfg, candidate_after, inputs=inputs)
        after_messages = A.candidate_issue_messages(candidate_issues_after)
    except RuntimeError as exc:
        candidate_after = None
        after_messages = [str(exc)]
    candidate_changed = not candidate_after or \
        candidate_after["digest"] != candidate_before["digest"]
    integrity = []
    if candidate_changed:
        integrity.append("index changed while gates were running")
    for message in after_messages:
        if message not in candidate_messages:
            integrity.append(message)
    if integrity:
        ok = False
        detail = "; ".join(integrity)
        print(f"\n  {C['red']}FAIL{C['reset']}  candidate integrity: {detail}")
        results.append({"name": "candidate-integrity", "passed": False,
                        "detail": detail, "exit": 1, "seconds": 0})
    candidate_ready = bool(candidate_before["changed_paths"]) and \
        not candidate_messages and not after_messages and not candidate_changed

    # A plan the implementer edited is a plan that no longer measures anything:
    # the work and the standard it is judged by came from the same hand. Treat it
    # as a failed gate, because that is what it is.
    try:
        drift = A.plan_drift(root)
    except Exception as exc:
        ok = False
        drift = []
        print(f"\n  {C['red']}FAIL{C['reset']}  plan baselines cannot be read: {exc}")
        results.append({"name": "plan-integrity", "passed": False,
                        "detail": f"unreadable: {exc}"[:200], "exit": 1, "seconds": 0})
    if drift:
        ok = False
        print(f"\n  {C['red']}FAIL{C['reset']}  plan changed after admission: "
              f"{', '.join(drift)}")
        print(f"  {C['dim']}the implementer reads its plan; it does not write to it{C['reset']}")
        results.append({"name": "plan-integrity", "passed": False,
                        "detail": f"drifted: {','.join(drift)}", "exit": 1, "seconds": 0})

    harness = _verify_harness_config(root)

    revs = A.reviews(root, cfg["reviews"], limit=1)
    rec = {"id": _verification_id(root), "at": datetime.now().isoformat(timespec="seconds"),
           "schema": 2, "profile": profile, "gates_digest": gates_digest, "work_profile": work_profile,
           "machine_lock": holds_lock,
           "by": "polyctl verify", "passed": ok,
           "gates": results, "plan_drift": drift,
           "candidate": candidate_before,
           "candidate_after": candidate_after,
           "candidate_ready": candidate_ready,
           "candidate_issues": candidate_messages + [
               message for message in after_messages if message not in candidate_messages
           ],
           # The paths isolation was judged by, from the definitions that ran; null is the whole tree (TRIAGE-HIGHS).
           "isolation_inputs": inputs,
           # Keep the worktree digest for telemetry and legacy readers. Commit
           # authority is bound to the immutable index candidate above.
           "tree": A.tree_digest(root, cfg),
           "review": revs[0][0] if revs else None,
           "review_verdict": revs[0][1] if revs else None,
           "head": A._git_text(root, "rev-parse", "--short", "HEAD"),
           # Size by kind, never one number (#34).
           "candidate_size": _candidate_size_or_none(root, candidate_before) if work_profile["size"] else None,
           # Which git measured the candidate, and that no shell or agent stood between (#51).
           "measured_by": A.measured_by(),
           # What a harness reads from the tree that changed and no person has seen (HARNESS-CONFIG).
           "harness_config": harness,
           "dirty": len([l for l in A._git_text(root, "status", "--short").split("\n") if l.strip()])}
    try:
        A.record_verification(root, rec)
    except Exception as exc:
        print(f"{C['red']}{C['b']}NOT RECORDED{C['reset']}  verification ledger: {exc}")
        return 2
    finally:
        release()

    print(f"\n{C['b']}{'PASS' if ok else 'FAIL'}{C['reset']}  recorded as {rec['id']}")
    if revs:
        col = C["green"] if "APPROVED" in (revs[0][1] or "").upper() else C["yellow"]
        print(f"{C['dim']}newest review:{C['reset']} {col}{revs[0][1]}{C['reset']} ({revs[0][0]})")
    return 0 if ok else 1


def _verification_id(root):
    """A verification's id: V- and the millisecond it is minted in, above the newest one recorded (LEADS-GATE).

    It was the second, and two runs in one second - two quick runs under one `polyctl lock`, on a machine
    whose pressure is not read - or a run after the clock stepped back recorded two verifications
    under one id, which a grant, a commit's Polyctl-Verification trailer and a report each name.
    A.unique_ms keeps one process's ids apart, and the newest id in the ledger keeps every run above
    the runs before it.
    """
    # Three digits of the process's id after the millisecond: two verifications under one held lock read the same
    # newest id in the same millisecond and recorded two runs under one id; each now goes above it by its own.
    salt = os.getpid() % 1000
    value = A.unique_ms() * 1000 + salt
    try:
        newest = str((A.latest_verification(root) or {}).get("id") or "")
    except Exception:
        newest = ""                       # an unreadable ledger refuses the record itself
    found = A.re.fullmatch(r"V-([0-9]+)", newest)
    above = (int(found.group(1)) // 1000 + 1) * 1000 + salt if found else value
    return f"V-{max(value, above)}"


def _verify_harness_config(root):
    """Name each change to what a harness reads from the tree that no person has seen, and what records it as seen;
    the verification's record of them (HARNESS-CONFIG).

    Not a failed gate: verification measures the candidate, and a change an implementer makes to its own instructions
    can be the slice. What holds is elsewhere - no wake, refill, nudge, hunt or lane starts in the tree until a person
    has seen it - and the record keeps what stood unseen when the gates ran.
    """
    try:
        unseen = A.unseen_harness_config(root)
    except Exception as exc:
        why = " ".join(str(exc).split())[:240]
        print(f"\n  {C['yellow']}harness configuration{C['reset']}  cannot be read ({why}); nothing polyctl starts in this "
              "tree runs until it can")
        return {"unreadable": why}
    if not unseen:
        return {"unseen": []}
    print(f"\n  {C['yellow']}harness configuration nobody has seen{C['reset']}  {len(unseen)} change(s) to what a "
          "harness reads from this tree:")
    for path, state, _ in unseen:
        print(f"    {A.shown_text(path)} ({A.HARNESS_CONFIG_STATES.get(state, state)})")
    print(f"  {C['dim']}not a failed gate; no wake, refill, nudge, hunt or lane starts here until a person reads them: "
          f"polyctl harness seen --by <name>{C['reset']}")
    return {"unseen": [{"path": path, "state": state, "sha256": sha} for path, state, sha in unseen],
            "digest": A.harness_config_digest(unseen)}


def _candidate_size_or_none(root, candidate):
    try:
        return A.candidate_size(root, candidate)
    except (RuntimeError, KeyError, TypeError):
        return None


def _latest_verification_or_problem(root):
    """The newest verification, or why the chained ledger cannot be read (#61)."""
    try:
        return A.latest_verification(root), None
    except Exception as exc:
        return None, str(exc)


def _boundary_review_refusals(root, evidence):
    """Hold an approval to the running slice's pinned boundary both when granting and when committing.

    The implementer can restore a board pointer after obtaining a grant without it. Matching names alone
    also prove nothing when the review could not read the file or compare it with its pinned commit.
    """
    pointer = A.boundary_pointer(A.running_slice(root))
    if not pointer:
        return []
    if not pointer[1]:
        return ["the running slice's boundary file names no commit; pin it with boundary: path@commit "
                "and run `polyctl review` again"]
    reviewed = evidence.get("boundary_file") if isinstance(evidence, dict) else None
    if not isinstance(reviewed, dict) or (reviewed.get("file"), reviewed.get("commit")) != pointer:
        return ["the review does not name the running slice's boundary file and commit; run `polyctl review` again"]
    digest = reviewed.get("sha256")
    if not (isinstance(digest, str) and A.re.fullmatch(r"sha256:[0-9a-f]{64}", digest)) \
            or not isinstance(reviewed.get("changed"), bool):
        return ["the review did not read the boundary file and compare it with its commit; run `polyctl review` again"]
    return []


def _verification_isolation_problem(root, record):
    """Bind the all-gate isolation scope without changing the existing profile digest's meaning.

    Another profile can narrow isolation without changing that digest. Older records with no scope remain
    readable history, but cannot establish which inputs isolated their candidate: they need a fresh verify.
    """
    if "isolation_inputs" not in record:
        return "verification does not record isolation inputs — re-run `polyctl verify`"
    if record["isolation_inputs"] != A.gate_inputs(root):
        return "verification isolation inputs changed — re-run `polyctl verify`"
    return None


def _unstaged_coordination_paths(root, candidate):
    """Staged coordination paths whose working-tree bytes differ from the index."""
    if not candidate or not candidate.get("changed_paths"):
        return []
    raw = A._git_output(root, "diff", "--name-only", "-z", "--no-renames", "--", *candidate["changed_paths"])
    return sorted({os.fsdecode(item) for item in raw.split(b"\0") if item}, key=os.fsencode)


def _commit_ok_coordination(cfg, args, candidate):
    """Grant or refuse a coordination-only commit: a person's act with `--by`, without product gates (COORDINATION-COMMIT)."""
    refusal = A.agent_harness_refusal()
    if refusal:
        print(refusal)
        return 2
    root = cfg["root"]
    now = A.tree_digest(root, cfg)
    scope = A.candidate_scope(candidate)
    by = (getattr(args, "by", None) or "").strip()
    ask = bool(getattr(args, "ask", False))
    wanted_digest = (getattr(args, "digest", None) or "").strip()
    digest = candidate["digest"]
    reasons = []
    role = A.invoking_role()
    if role:
        reasons.append(f"a coordination commit is a person's act, not the {role}'s")
    if not by or not by.isprintable() or len(by) > 80:
        reasons.append(
            "--by is required: staged candidate holds only coordination paths, "
            "and a coordination commit is a person's act (polyctl commit-ok --by <name> --ask)"
        )
    elif by.lower() in _agent_names(cfg):
        reasons.append(f"--by names an agent or a role ({by}); a coordination commit is a person's act")
    if ask and wanted_digest:
        reasons.append("pass either --ask or --digest, not both")
    product_flags = [
        flag
        for flag, given in (
            ("--review", getattr(args, "review", None) is not None),
            ("--author", bool(getattr(args, "authors", None))),
            ("--verify", bool(getattr(args, "verify", False))),
            ("-p/--profile", getattr(args, "profile", None) is not None),
        )
        if given
    ]
    if product_flags:
        reasons.append(
            f"{', '.join(product_flags)} cannot be used on a coordination commit: "
            "a coordination commit is granted on a person's act alone, with no review or verification to bind"
        )
    try:
        unstaged = _unstaged_coordination_paths(root, candidate)
    except Exception as exc:
        reasons.append(f"cannot measure unstaged coordination paths: {exc}")
    else:
        if unstaged:
            reasons.append(
                f"unstaged changes on staged coordination path(s) ({', '.join(unstaged)}) — "
                "stage or revert them so what is checked is what lands"
            )
    try:
        unseen = A.unseen_harness_config(root)
    except Exception as exc:
        reasons.append(f"cannot measure harness configuration changes: {exc}")
    else:
        if unseen:
            reasons.append(
                f"unseen harness configuration ({A.harness_config_line(unseen)}) cannot ride a coordination grant — "
                "run `polyctl harness seen --ask` first"
            )
    held = A.hold_state(root)
    if held:
        reasons.append(f"project is held by {held.get('by')}: {held.get('reason', '')}")
    for message in A.urgent_messages(root, cfg):
        reasons.append(f"urgent message unacknowledged: {message['id']} — {message['title']}")

    def _refuse(extra=()):
        all_reasons = list(reasons) + list(extra)
        try:
            A.record_authority(root, False, all_reasons, now, None, candidate=candidate, scope=scope)
        except Exception as exc:
            all_reasons.append(f"authority ledger cannot record refusal: {exc}")
        print(f"{C['red']}{C['b']}REFUSED{C['reset']}")
        for reason in all_reasons:
            print(f"  {C['red']}·{C['reset']} {A.shown_text(reason)}")
        return 1

    if reasons:
        return _refuse()

    digest_cmd = f"  polyctl commit-ok --by {A.copyable_word(by)} --digest {digest}"
    if wanted_digest:
        if wanted_digest != digest:
            return _refuse([
                f"--digest {wanted_digest} does not match the staged candidate ({digest}); "
                f"read the staged paths again:\n{digest_cmd}"
            ])
        confirmed_via = "digest"
    elif ask:
        print(f"{C['b']}Coordination candidate{C['reset']} ({candidate['changed_count']} path(s), "
              f"index tree {candidate['index_tree']}):")
        for path in candidate["changed_paths"]:
            print(f"  · {A.shown_text(path)}")
        print(f"  {C['dim']}digest {digest}{C['reset']}")
        answer = _confirm(
            f"Grant this coordination commit as {A.shown_text(by)} ({digest[:12]})? [y/N]: "
        )
        if answer is None:
            return _refuse([
                f"--ask needs an interactive terminal; run this in one, or pass the digest:\n{digest_cmd}"
            ])
        if not answer:
            return _refuse(["not confirmed at the terminal"])
        after_reasons = []
        try:
            current = A.index_candidate(root)
            unstaged_after = _unstaged_coordination_paths(root, current)
        except Exception as exc:
            after_reasons.append(f"cannot measure unstaged coordination paths: {exc}")
        else:
            if current["digest"] != digest or unstaged_after:
                after_reasons.append(
                    "staged coordination candidate changed while waiting for confirmation; read it again"
                )
        try:
            unseen_after = A.unseen_harness_config(root)
        except Exception as exc:
            after_reasons.append(f"cannot measure harness configuration changes: {exc}")
        else:
            if unseen_after:
                after_reasons.append(
                    "harness configuration changed while waiting for confirmation — "
                    "run `polyctl harness seen --ask` first"
                )
        held = A.hold_state(root)
        if held:
            after_reasons.append(f"project is held by {held.get('by')}: {held.get('reason', '')}")
        for message in A.urgent_messages(root, cfg):
            after_reasons.append(f"urgent message unacknowledged: {message['id']} — {message['title']}")
        if after_reasons:
            return _refuse(after_reasons)
        confirmed_via = "ask"
    else:
        print(f"{C['b']}Coordination candidate{C['reset']} ({candidate['changed_count']} path(s), "
              f"index tree {candidate['index_tree']}):")
        for path in candidate["changed_paths"]:
            print(f"  · {A.shown_text(path)}")
        print(f"  {C['dim']}digest {digest}{C['reset']}")
        return _refuse([
            f"confirm on an interactive terminal with --ask, or pass the digest of this exact candidate:\n{digest_cmd}"
        ])

    user, interactive = A._login_and_terminal()
    coordination = {
        "by": by,
        "user": user,
        "interactive": interactive or confirmed_via == "ask",
        "confirmed": confirmed_via,
        "digest": digest,
        "paths": list(candidate["changed_paths"]),
    }
    token = f"C-{A.unique_ns()}"
    try:
        A.record_authority(
            root, True, [], now, None, token,
            candidate=candidate, scope=scope, coordination=coordination,
        )
    except Exception as exc:
        print(f"{C['red']}{C['b']}REFUSED{C['reset']}\n  {C['red']}·{C['reset']} "
              f"authority ledger cannot record grant: {exc}")
        return 1
    print(f"{C['green']}{C['b']}GRANTED{C['reset']}  {token}")
    print(f"  {C['dim']}coordination by {_person_line(coordination)} · "
          f"{candidate['changed_count']} path(s){C['reset']}")
    print(f"  {C['dim']}index tree {candidate['index_tree']}{C['reset']}")
    return 0


def _cmd_commit_ok_bare(cfg, args):
    """Grant authority only for the exact, isolated tree in Git's index."""
    root = cfg["root"]
    try:
        candidate = A.index_candidate(root)
        issues = A.candidate_worktree_issues(root, cfg, candidate)
    except RuntimeError as exc:
        print(f"{C['red']}{C['b']}REFUSED{C['reset']}\n  {C['red']}·{C['reset']} {exc}")
        return 1
    if A.coordination_candidate(candidate, cfg):
        return _commit_ok_coordination(cfg, args, candidate)
    if (getattr(args, "by", None) is not None
            or getattr(args, "ask", False)
            or getattr(args, "digest", None) is not None):
        refusal = A.agent_harness_refusal()
        if refusal:
            print(refusal)
            return 2
        reasons = A.candidate_issue_messages(issues)
        if not candidate["changed_paths"]:
            reasons.insert(0, "no staged candidate — stage exactly what you intend to commit")
        elif not issues.get("staged_coordination"):
            reasons.append("--by is only for a coordination commit: staged candidate holds product paths")
        try:
            A.record_authority(
                root, False, reasons, A.tree_digest(root, cfg), None,
                candidate=candidate, scope=A.candidate_scope(candidate),
            )
        except Exception as exc:
            reasons.append(f"authority ledger cannot record refusal: {exc}")
        print(f"{C['red']}{C['b']}REFUSED{C['reset']}")
        for reason in reasons:
            print(f"  {C['red']}·{C['reset']} {A.shown_text(reason)}")
        return 1
    try:
        work_profile = A.active_work_profile(cfg)
    except ValueError as exc:
        print(f"REFUSED: {exc}")
        return 1
    if getattr(args, "authors", None):
        refused = _state_authors_given(cfg, args.authors, candidate)[1]
        if refused:
            print(f"{C['red']}{C['b']}REFUSED{C['reset']}\n  {C['red']}·{C['reset']} {A.shown_text(refused)}")
            return 1
    try:
        # Who wrote these bytes, as stated for them, never the implementer role (FAB-4945).
        authorship = _candidate_authorship(cfg, candidate)
    except Exception as exc:
        print(f"{C['red']}{C['b']}REFUSED{C['reset']}\n  {C['red']}·{C['reset']} the record of who wrote the candidate "
              f"cannot be read: {exc}")
        return 1
    strict = M.is_strict(cfg)
    matrix_resolution = None
    if strict:
        try:
            # A waiver may bypass a review, but never malformed declarations or
            # a runtime implementer that disagrees with its bound identity.
            matrix_resolution = _resolve_matrix(cfg, authorship, require_independent=False)
        except M.MatrixError as exc:
            print(f"{C['red']}{C['b']}REFUSED{C['reset']}")
            for problem in exc.problems:
                print(f"  {C['red']}·{C['reset']} capability matrix: {problem}")
            return 1
    wanted = getattr(args, "review", None)
    if wanted:
        # A submitted review grants only the tree it pinned (S1).
        state = _review_state(root, wanted)
        refusal = (f"no submitted review {wanted}" if not state
                   else f"{wanted} is {state.get('state')}, not finished" if state.get("state") != "finished"
                   else f"the staged tree is not the tree {wanted} reviewed: staged {candidate['index_tree']}, "
                        f"reviewed {state.get('tree')}" if state.get("tree") != candidate["index_tree"]
                   else None)
        if refusal:
            print(f"{C['red']}{C['b']}REFUSED{C['reset']}\n  {C['red']}·{C['reset']} {refusal}")
            return 1
    now = A.tree_digest(root, cfg)       # legacy/audit surface, not commit identity
    ver, ver_problem = _latest_verification_or_problem(root)
    running = [it["id"] for it in A.board(root)["running"]]

    def verification_matches(record):
        measured = (record or {}).get("candidate") or {}
        if not (record and record.get("candidate_ready")
                and measured.get("digest") == candidate["digest"]
                and A.gate_definitions_digest(root, record.get("profile")) == record.get("gates_digest")
                and not _verification_isolation_problem(root, record)):
            return False
        if A.work_profile_problems(root, work_profile, record):
            return False
        if record.get("passed"):
            return True
        waivable, _ = A.verification_waivable_gates(root, record)
        if not waivable:
            return False
        try:
            gwaiver, _ = A.gates_waiver_for(root, running, candidate["digest"], failed_gates=waivable)
        except Exception:
            return False
        return gwaiver is not None

    if getattr(args, "verify", False) and not verification_matches(ver):
        from types import SimpleNamespace
        print(f"{C['dim']}verification stale or missing — running the work type's gates first{C['reset']}")
        cmd_verify(cfg, SimpleNamespace(
            profile=getattr(args, "profile", None), wait=900
        ))
        candidate = A.index_candidate(root)
        issues = A.candidate_worktree_issues(root, cfg, candidate)
        now = A.tree_digest(root, cfg)
        ver, ver_problem = _latest_verification_or_problem(root)

    reasons = []
    reasons.extend(A.work_profile_problems(root, work_profile, ver))
    if project_mode(cfg) == "full":
        reasons.extend(A.slice_type_authority_problems(root))
    gates_waiver = None
    waivable_failed = None
    if not candidate["changed_paths"]:
        reasons.append("no staged candidate — stage exactly what you intend to commit")
    reasons.extend(A.candidate_issue_messages(issues))
    if issues.get("worktree_noise"):
        # Listed, never fatal: no declared gate reads these paths (#16).
        print(f"{C['dim']}worktree noise, outside the candidate and every gate's inputs: "
              f"{', '.join(issues['worktree_noise'])}{C['reset']}")
    if ver_problem:
        reasons.append(f"verification ledger is unreadable: {ver_problem}")
    elif not ver:
        reasons.append("no verification record — run `polyctl verify`")
    else:
        ver_reasons = []
        measured = ver.get("candidate")
        if not measured:
            ver_reasons.append(f"{ver['id']} predates index-candidate binding — re-run `polyctl verify`")
        elif measured.get("digest") != candidate["digest"]:
            ver_reasons.append(
                f"index changed since {ver['id']} — expected {measured.get('index_tree')}, "
                f"got {candidate['index_tree']}"
            )
        elif not ver.get("candidate_ready"):
            detail = "; ".join(ver.get("candidate_issues") or [])
            ver_reasons.append(f"{ver['id']} did not verify an isolated staged candidate"
                               + (f": {detail}" if detail else ""))
        if A.gate_definitions_digest(root, ver.get("profile")) != ver.get("gates_digest"):
            ver_reasons.append(f"gate definitions changed since {ver['id']} — re-run `polyctl verify`")
        isolation_problem = _verification_isolation_problem(root, ver)
        if isolation_problem:
            ver_reasons.append(isolation_problem)
        if not ver.get("passed"):
            failed = [g["name"] for g in ver.get("gates", []) if not g.get("passed")]
            waivable_failed, unwaivable_why = A.verification_waivable_gates(root, ver)
            gates_waiver_notes = []
            if waivable_failed and not ver_reasons:
                try:
                    gates_waiver, gates_waiver_notes = A.gates_waiver_for(
                        root, running, candidate["digest"], failed_gates=waivable_failed
                    )
                except Exception as exc:
                    gates_waiver, gates_waiver_notes = None, [f"waiver ledger is unreadable: {exc}"]
            elif not ver_reasons:
                try:
                    _, gates_waiver_notes = A.gates_waiver_for(root, running, candidate["digest"])
                except Exception as exc:
                    gates_waiver_notes = [f"waiver ledger is unreadable: {exc}"]
            if gates_waiver:
                print(f"{C['yellow']}gates waived{C['reset']} ({', '.join(waivable_failed)}) by "
                      f"{gates_waiver['by']} ({gates_waiver['id']}): "
                      f"{gates_waiver['why'][:80]} — reconcile with `polyctl catchup`")
            else:
                reasons.append(f"last verification failed: {', '.join(failed) or ver['id']}")
                if unwaivable_why:
                    try:
                        has_open_gates_waiver = bool(A.open_waivers(root, gate="gates"))
                    except Exception:
                        has_open_gates_waiver = False
                    if has_open_gates_waiver:
                        reasons.append(unwaivable_why)
                reasons.extend(gates_waiver_notes)
        reasons.extend(ver_reasons)

    try:
        drift = A.plan_drift(root)
    except Exception as exc:
        drift = []
        reasons.append(f"plan baselines cannot be read: {exc}")
    # A slice the board declares move-only moves text and changes nothing (#44).
    move_only = [it["id"] for it in A.board(root)["running"] if "move-only" in (it.get("notes") or {})]
    move_proof, unproven = None, []
    if move_only:
        try:
            split = A.split_moves(root)
        except RuntimeError as exc:
            split = {"moved": [], "problems": [f"the candidate cannot be read: {exc}"]}
        reasons.extend(f"{move_only[0]} is move-only: {problem}" for problem in split["problems"])
        # The proof reads Python definitions. A grant keeps it only when it covers every staged
        # path, and a waived review of what lands then closes on it, run again (#44).
        unproven = [path for path in candidate["changed_paths"] if not path.endswith(".py")]
        if not split["problems"] and not unproven:
            move_proof = {"slice": move_only[0], "moved": len(split["moved"])}
    if drift:
        reasons.append(f"plan edited after admission: {', '.join(drift)}")

    from . import features as F
    try:
        waiver, waiver_notes = A.review_waiver_for(root, running, candidate["digest"])
    except Exception as exc:
        waiver, waiver_notes = None, [f"waiver ledger is unreadable: {exc}"]
    review_required = F.enabled(cfg, "review") or work_profile["reviewer_families"] == 2
    if "review" in F.unrecorded(cfg):
        # A config the implementer can write turned review off; it is off only on a person's record (FEATURE-RECORDED).
        reasons_note = ("review is off in .polyctl/config.json with no person's record, so it stays required: "
                        "polyctl features off review --by <name>")
        print(f"{C['yellow']}{reasons_note}{C['reset']}")
    try:
        decision = A.candidate_review_decision(root, cfg["reviews"], candidate["digest"])
    except Exception as exc:
        decision = {"match": None, "problem": f"review ledger is unreadable: {exc}"}
    match = decision["match"]
    review_name, evidence, rwho = None, None, None
    strict_reviewer_identity = None
    review_tier = unstated = None
    scope = A.candidate_scope(candidate)
    from . import tiers as T

    def bound_review():
        """What the review bound to this candidate grants: (its fields, why it does not hold)."""
        name, _, body, ev = match
        fields = {"review_name": name, "rbody": body, "evidence": ev, "scope": None, "rwho": None,
                  "strict_reviewer_identity": None, "review_tier": None}
        why = []
        recorded_authorship = ev.get("authorship") if isinstance(ev, dict) else None
        fields["authorship"] = _candidate_authorship(cfg, candidate, recorded_authorship)
        reviewed_scope, integrity_reasons = A.candidate_review_integrity(root, candidate, ev)
        why.extend(f"{name}: {reason}" for reason in integrity_reasons)
        why.extend(f"{name}: {reason}" for reason in _boundary_review_refusals(root, ev))
        # A boundary that lists criteria lands only when the review found every one met (CRITERIA-VERDICTS).
        why.extend(f"{name}: {reason}" for reason in A.criteria_refusals(ev))
        why.extend(_work_review_refusals(cfg, work_profile, ev, matrix_resolution))
        fields["scope"] = reviewed_scope
        if strict:
            why.extend(f"{name}: {reason}" for reason in M.review_evidence_problems(matrix_resolution, ev))
            identity = ev.get("reviewer_identity") if isinstance(ev, dict) else None
            fields["strict_reviewer_identity"] = identity
            fields["rwho"] = (identity or {}).get("binding") if isinstance(identity, dict) else None
            tiers = []
            for binding in _answered_by(ev, fields["rwho"]):
                route = next((route for route in matrix_resolution["reviewers"]
                              if route["identity"]["binding"] == binding), {})
                tiers.append(route.get("tier"))
                if binding != fields["rwho"] and not route.get("eligible"):
                    why.append(f"{name}: {binding} answered part of it, and may not review this candidate: "
                               f"{route.get('ineligible_reason') or 'it is no reviewer binding now'}")
            fields["review_tier"] = T.held_to(T.weakest(tiers), _stated(fields["authorship"]))
        else:
            # Who reviewed is read from the evidence polyctl wrote, never from the
            # artefact's text, where the implementer's boundary appears too (#60).
            recorded = ev.get("reviewer") if isinstance(ev, dict) else None
            who = recorded.get("id") if isinstance(recorded, dict) else None
            if not isinstance(who, str) or not who:
                who = None
                why.append(f"{name} records no reviewer in its evidence — run `polyctl review` again")
            else:
                # The tier it was recorded in must still hold: a withdrawn opt-in grants nothing (REVIEW-TIERS).
                fields["review_tier"], refused = _recorded_review_tier(cfg, ev, who)
                if refused == "it runs as the implementer":
                    why.append(f"the review was written by the implementer ({who})")
                elif refused:
                    why.append(f"the review's reviewer {who} may not review this "
                               f"{'candidate' if _stated(fields['authorship']) else 'implementer'}: {refused}")
            fields["rwho"] = who
        # A person is of no model family, so a person's review stands whoever wrote the candidate.
        if not _stated(fields["authorship"]) and fields["review_tier"] != T.PERSON:
            refused = _refuses_unstated(cfg)
            fields["unstated"] = _unstated_text(cfg, fields["authorship"], ev.get("slice") if isinstance(ev, dict) else None,
                                                refused)
            if recorded_authorship is None:
                fields["unstated"] = f"{name} is from before polyctl recorded who wrote a candidate: author not recorded. " \
                                     + fields["unstated"]
            if refused:
                why.append(fields["unstated"])
        elif not _stated(fields["authorship"]):
            fields["authorship"] = None
        return fields, why

    if work_profile["reviewer_families"] == 2:
        waiver = None
    no_eligible = strict and not any(route["eligible"] for route in matrix_resolution["reviewers"])
    bound, bound_why = bound_review() if review_required and match and not no_eligible else (None, [])
    if not review_required:
        pass
    elif bound is not None and (not bound_why or not waiver):
        # A candidate a review is bound to stands on that review, and an open waiver is left for what needs
        # one: the waiver was asked first, and a reviewed candidate was granted as waived, the review
        # unrecorded and the waiver spent on it (WAIVER-BOUND-2).
        reasons.extend(bound_why)
        review_name, _, evidence = bound["review_name"], bound["rbody"], bound["evidence"]
        rwho, review_tier = bound["rwho"], bound["review_tier"]
        authorship, unstated = bound["authorship"], bound.get("unstated")
        strict_reviewer_identity = bound["strict_reviewer_identity"]
        if bound["scope"] is not None:
            scope = bound["scope"]
        waiver = None
    elif waiver:
        if bound_why:
            print(f"{C['dim']}the review bound to this candidate does not hold ({bound_why[0]}); "
                  f"the waiver stands in{C['reset']}")
        print(f"{C['yellow']}review waived{C['reset']} by {waiver['by']} ({waiver['id']}): "
              f"{waiver['why'][:80]} — reconcile with `polyctl catchup`")
    elif no_eligible:
        reasons.append("capability matrix has no independently eligible reviewer")
    else:
        reasons.append(decision["problem"]
                       or "no APPROVED prospective review is bound to this staged candidate")
        reasons.extend(waiver_notes)

    # A proof from another running slice cannot retire this slice's waiver (TRIAGE-4-REST).
    proof_note = None
    if move_proof:
        authorising_slice = (waiver.get("slice") if review_required and waiver
                             else evidence.get("slice") if evidence else None)
        if len(move_only) != 1:
            proof_note = "more than one move-only slice is running; review the range or name it with --move-only --by"
        elif authorising_slice != move_proof["slice"]:
            proof_note = ("the authorising waiver or review does not name the running move-only slice; "
                          "review the range or name it with --move-only --by")
        if proof_note:
            move_proof = None

    held = A.hold_state(root)
    if held:
        reasons.append(f"project is held by {held.get('by')}: {held.get('reason','')}")
    for message in A.urgent_messages(root, cfg):
        reasons.append(
            f"urgent message unacknowledged: {message['id']} — {message['title']}"
        )

    strict_authority = M.authority_fields(
        matrix_resolution, strict_reviewer_identity
    ) if strict else {}
    if reasons:
        print(f"{C['red']}{C['b']}REFUSED{C['reset']}")
        for reason in reasons:
            print(f"  {C['red']}·{C['reset']} {A.shown_text(reason)}")
        try:
            A.record_authority(
                root, False, reasons, now, (ver or {}).get("id"),
                candidate=candidate, scope=scope, **strict_authority,
            )
        except Exception as exc:
            # A broken predecessor chain is itself a refusal condition. Never
            # traceback into ambiguity or imply that the refusal was recorded.
            print(f"  {C['dim']}authority refusal could not be recorded: {exc}{C['reset']}")
        return 1

    token = f"C-{A.unique_ns()}"
    waived = review_required and waiver
    primary_waiver = waiver["id"] if waived else (gates_waiver["id"] if gates_waiver else None)
    extra_gates_waiver = gates_waiver["id"] if (waived and gates_waiver) else None
    try:
        # A waived candidate is reviewed after it lands, held to the family that wrote it (#65).
        author = A.grant_author(cfg, matrix_resolution["implementer_identity"] if strict else None) \
            if waived else None
        if not review_name and not _stated(authorship):
            authorship = None                               # no review rests on who wrote it; the waiver's author stands
        if author is not None and authorship:
            # Its later review is held to who is said to have written it beside the role that lands it, never in its
            # place: a statement any agent can make would let that role's own family review it (FAB-4945).
            author["claimed"] = {"authors": _stated(authorship), "stated_by": authorship.get("stated_by") or []}
            if not author["family"] and not _person_stated(authorship):
                guess = _implementer_guess(cfg).get("family")
                author.update({"guess": guess} if guess else {})
        A.record_authority(
            root, True, [], now, ver["id"], token,
            review=review_name, reviewer=rwho, candidate=candidate, scope=scope,
            waiver=primary_waiver, gates_waiver=extra_gates_waiver,
            waived_gates=waivable_failed if gates_waiver else None,
            author=author, move_only=move_proof, work_profile=work_profile, authorship=authorship,
            **strict_authority,
        )
    except Exception as exc:
        # Corruption and lock failures are as decisive as an I/O failure: no
        # durable chained row means no authority exists.
        print(f"{C['red']}{C['b']}REFUSED{C['reset']}")
        print(f"  {C['red']}·{C['reset']} could not persist authority grant: {exc}")
        if "has no 'previous' field" in str(exc):
            print("  legacy ledger — archive .polyctl/ledger/authority.jsonl and re-run polyctl commit-ok (docs/ledger.md)")
        return 1

    ver_summary = (f"{ver['id']} (waived {', '.join(waivable_failed)}: {gates_waiver['id']})"
                   if gates_waiver else ver["id"])
    rev_summary = review_name or (f"waived ({waiver['id']})" if waived else "waived/off")
    print(f"{C['green']}{C['b']}GRANTED{C['reset']}  {token}")
    print(f"  {C['dim']}verified{C['reset']} {ver_summary} · "
          f"{C['dim']}review{C['reset']} {rev_summary}")
    if _stated(authorship):
        print(f"  {C['dim']}author{C['reset']} "
              f"{A.shown_text(_authors_text(authorship))} (stated, not proven)")
    for line in _contradictions(authorship):
        print(f"  {C['yellow']}contradiction{C['reset']} {A.shown_text(line)}")
    if review_name and T.weaker(review_tier):
        person = f" ({_person_line(evidence.get('person'))})" if review_tier == T.PERSON else ""
        print(f"  {C['yellow']}tier{C['reset']} {T.label(review_tier)}{person}")
    elif review_name and review_tier is None and not strict:
        print(f"  {C['yellow']}tier{C['reset']} not established: no implementer is configured to compare the "
              "reviewer with — polyctl doctor")
    if unstated:
        print(f"  {C['yellow']}warning{C['reset']} {A.shown_text(unstated)}")
    print(f"  {C['dim']}index tree{C['reset']} {candidate['index_tree']}")
    if move_proof:
        print(f"  {C['dim']}move proof{C['reset']} {move_proof['moved']} definition(s) moved byte for byte, "
              "recorded with the grant")
    elif proof_note:
        print(f"  {C['dim']}no move proof recorded: {proof_note}{C['reset']}")
    elif unproven:
        print(f"  {C['dim']}no move proof recorded: it reads Python definitions, and the candidate also "
              f"changes {', '.join(unproven)}{C['reset']}")
    print(f"\n  {C['dim']}This grant names only the staged index above; push is never covered.{C['reset']}")
    return 0


PROJECT_MARKER = ".polyctl-project"
PROJECT_MARKER_BYTES = b"polyctl-project-v1\n"
# One command adopts polyctl state no tracked marker covers (INIT-ADOPTION). Every message about such a
# project spelled out a recipe instead - write the marker, stage it, land it - with `polyctl hooks install`
# still to follow, and that command refused the project until the marker was staged.
PROJECT_ADOPT_COMMAND = "polyctl init --adopt"
PROJECT_ADOPT_HINT = (
    f"{PROJECT_ADOPT_COMMAND} stages {PROJECT_MARKER} and installs the current hooks; "
    "then land it through polyctl commit-ok"
)
PROJECT_INIT_COMMAND = f"polyctl init --profile {A.default_profile()}"


def _project_refusal(problem):
    return (
        f"{PROJECT_MARKER} marks polyctl enrollment, but polyctl project state is "
        f"missing/unreadable: {problem}; run: {PROJECT_INIT_COMMAND}"
    )


# The pre-commit hook names the top of the working tree Git ran it in, so polyctl can hold its authority to that one
# repository and refuse a planted `.git` that would move it elsewhere (NESTED-GIT).
COMMIT_TOP_ENV = "POLYCTL_COMMIT_TOP"


def _repository_identity(where):
    """(the working-tree top, the shared git directory) the repository `git -C <where>` resolves to, each a real path.

    Both come from Git run through `_hook_git`, which drops an inherited GIT_DIR and the rest of the repository
    environment, so what an agent exported cannot move them; only a `.git` in the tree can, which is what the caller
    tests for (NESTED-GIT).
    """
    top = _hook_real(where, _hook_output_path(
        _hook_git(where, "rev-parse", "--show-toplevel", bound=False), "--show-toplevel"))
    git_dir = _hook_real(where, _hook_output_path(
        _hook_git(where, "rev-parse", "--git-common-dir", bound=False), "--git-common-dir"))
    return top, git_dir


def _project_repository_top(root):
    """Use the hook's top; otherwise find enrollment above the original project path (NESTED-GIT).

    The hook overwrites POLYCTL_COMMIT_TOP with Git's physical cwd. No repository discovered through the
    project, before or after resolving symlinks, may override that authority. Outside a hook, keep
    the lexical path first: resolving it before searching loses an enrolled ancestor when a project
    directory is replaced by a symlink. Only without that evidence try the resolved path.
    """
    hint = os.environ.get(COMMIT_TOP_ENV)
    if hint is not None:
        if not hint:
            raise _HookResolutionError("POLYCTL_COMMIT_TOP is empty")
        return os.path.realpath(os.path.abspath(os.path.expanduser(hint)))
    root = os.path.abspath(root)
    return (_project_ancestor_repository_top(root)
            or _project_ancestor_repository_top(os.path.realpath(root)))


def _project_ancestor_repository_top(root):
    """Find the outermost ancestor with evidence for this path without resolving it first (NESTED-GIT).

    A planted intermediate repository can track the marker too, so every ancestor must be searched. HEAD and
    index alone forget enrollment on orphan and pre-marker branches: another ref's history or the record in
    the common git directory still binds them. An unreadable record is evidence too, as in enrollment itself.
    The old record names a repository, not all its project paths; without history to distinguish them it must
    conservatively claim descendants.
    """
    anchor = None
    parent = os.path.dirname(root)
    while True:
        if os.path.lexists(os.path.join(parent, ".git")):
            marker = os.path.relpath(os.path.join(root, PROJECT_MARKER), parent).replace(os.sep, "/")
            indexed = _hook_git(parent, "ls-files", "--stage", "-z", "--", marker, bound=False)
            headed = _hook_git(parent, "ls-tree", "-z", "HEAD", "--", marker, bound=False)
            if (indexed.returncode == 0 and indexed.stdout) or (headed.returncode == 0 and headed.stdout):
                anchor = parent
            else:
                history = _hook_git(parent, "log", "--all", "-1", "--format=%H", "--", marker, bound=False)
                common = _hook_git(parent, "rev-parse", "--git-common-dir", bound=False)
                recorded = common.returncode == 0 and os.path.lexists(os.path.join(
                    _hook_real(parent, _hook_output_path(common, "--git-common-dir")), A.ENROLLMENT_RECORD))
                if (history.returncode == 0 and history.stdout.strip()) or recorded:
                    anchor = parent
        if parent == os.path.dirname(parent):
            break
        parent = os.path.dirname(parent)
    return os.path.realpath(anchor) if anchor else None


def _commit_repository_binding(root):
    """Refuse when the repository `git -C <root>` resolves to is not the one the commit is being made in; else None.

    polyctl runs every enrollment and candidate query as `git -C <project root>`. Where the project is a subdirectory of
    its repository, an implementer agent - which may write any file in the working tree (docs/threat-model.md) - can
    plant `<project>/.git`, or a `.git` anywhere between the project and the repository's top: a directory holding a
    second repository whose history added and then removed the marker, a `gitdir:` file, or a symlink. Git then
    resolves `git -C <project>` to that other repository, `_project_enrollment` reads the project as uninitialized,
    and `polyctl commit-check` exits 0, so a commit of the outer repository lands unchecked (NESTED-GIT).

    The pre-commit hook names in POLYCTL_COMMIT_TOP the top of the working tree Git set as the hook's current directory -
    the repository whose commit it guards - taken from `pwd -P`, never from a Git query, so a planted `.git` cannot
    move it. This binds polyctl's authority to that one repository: the top and shared git directory that `git -C <root>`
    resolves to must be its. A planted `.git` FILE, directory or symlink all fail the test, because each makes
    `rev-parse --show-toplevel` answer another repository's top - a `.git` at the project root answers the root
    itself, one between answers the directory that holds it - and the git-common-dir is checked too, so even a `.git`
    symlink whose worktree top coincided would part on the shared directory. Where the top cannot be resolved polyctl
    refuses rather than guess, and a refusal names what was found and what to do.

    The hook's top takes precedence over all ancestor evidence, including forged history reached through a
    directory symlink. Without a hook, lexical ancestor evidence is checked before resolved ancestors. No
    environment variable is needed by hooks, prove, doctor, remove or adoption.
    """
    anchor_raw = os.environ.get(COMMIT_TOP_ENV) or "an ancestor repository"
    try:
        anchor_raw = _project_repository_top(root)
        if not anchor_raw:
            return None
        resolved_top, resolved_git_dir = _repository_identity(root)
        anchor_top, anchor_git_dir = _repository_identity(
            os.path.realpath(os.path.abspath(os.path.expanduser(anchor_raw))))
    except _HookResolutionError as exc:
        return (
            f"polyctl cannot rule out a repository redirect: it cannot confirm that {root} is the repository being "
            f"committed at {anchor_raw}: {exc}. It refuses "
            "rather than judge a repository that may not be the one the commit lands in; look for a .git planted in "
            "or above the project; remove that redirect, then try again"
        )
    # A directory symlink can also substitute a different marker path inside the same repository.
    # Resolve the spelling above the repository top, but keep every component below it (NESTED-GIT).
    directory_redirect = False
    project_path = os.path.abspath(root)
    parent = project_path
    while True:
        if os.path.realpath(parent) == anchor_top and not os.path.islink(parent):
            expected = os.path.normpath(os.path.join(anchor_top, os.path.relpath(project_path, parent)))
            directory_redirect = os.path.realpath(project_path) != expected
            break
        if parent == os.path.dirname(parent):
            break
        parent = os.path.dirname(parent)
    if resolved_top != anchor_top or resolved_git_dir != anchor_git_dir or directory_redirect:
        return (
            f"the commit is being made in the repository at {anchor_top}, but git in {root} resolves to the "
            f"repository at {resolved_top}: a planted .git or project-directory symlink redirects it. polyctl "
            f"will not move its commit authority to another repository — remove the planted .git or directory symlink "
            f"in or above the project, "
            f"then retry from {anchor_top}"
        )
    return None


def _project_index_env(root, index_file=None):
    """Return Git's active-index override without other inherited bindings."""
    if index_file is None:
        if "GIT_INDEX_FILE" not in os.environ:
            return None, None
        value = os.environ["GIT_INDEX_FILE"]
    else:
        value = index_file
    if not value:
        return None, "GIT_INDEX_FILE is set but empty"
    if not os.path.isabs(value):
        # The Git query below runs with ``cwd=root``. Resolve its relative index
        # exactly there before the sanitized environment is constructed, so a
        # direct ``polyctl commit-check`` and the installed hook measure the same
        # active candidate.
        value = os.path.abspath(os.path.join(root, value))
    return {"GIT_INDEX_FILE": value}, None


def _marker_blob(root, oid, extra_env):
    result = _hook_git(root, "cat-file", "blob", oid, extra_env=extra_env)
    if result.returncode:
        detail = result.stderr.decode(UTF8, "replace").strip()[:160]
        return None, detail or f"git cat-file exited {result.returncode}"
    return result.stdout, None


def _index_project_marker(root, index_file=None):
    extra_env, problem = _project_index_env(root, index_file)
    if problem:
        return {"status": "unknown", "detail": problem}
    if extra_env:
        try:
            with open(extra_env["GIT_INDEX_FILE"], "rb") as fh:
                fh.read(1)
        except FileNotFoundError as exc:
            # Git defines a nonexistent index as empty. A dangling symlink is an
            # existing override we cannot read, not a new empty index.
            if os.path.lexists(extra_env["GIT_INDEX_FILE"]):
                return {"status": "unknown", "detail": f"active index cannot be read: {exc}"}
        except OSError as exc:
            return {"status": "unknown", "detail": f"active index cannot be read: {exc}"}
    result = _hook_git(
        root, "ls-files", "--stage", "-z", "--", PROJECT_MARKER,
        extra_env=extra_env,
    )
    if result.returncode:
        detail = result.stderr.decode(UTF8, "replace").strip()[:160]
        return {
            "status": "unknown",
            "detail": "active index marker query failed: "
                      + (detail or f"git exit {result.returncode}"),
        }
    rows = [row for row in result.stdout.split(b"\0") if row]
    if not rows:
        return {"status": "absent"}
    if len(rows) != 1 or b"\t" not in rows[0]:
        return {"status": "invalid", "detail": "active index marker is unmerged"}
    metadata, path = rows[0].split(b"\t", 1)
    fields = metadata.split()
    if len(fields) != 3 or fields[2] != b"0" or path != PROJECT_MARKER.encode("ascii"):
        return {"status": "invalid", "detail": "active index marker entry is malformed"}
    try:
        mode, oid = fields[0].decode("ascii"), fields[1].decode("ascii")
    except UnicodeError:
        return {"status": "invalid", "detail": "active index marker entry is not ASCII"}
    if mode not in ("100644", "100755"):
        return {"status": "invalid", "detail": f"active index marker has type/mode {mode}"}
    data, error = _marker_blob(root, oid, extra_env)
    if error:
        return {"status": "unknown", "detail": "active index marker blob is unreadable: " + error}
    if data != PROJECT_MARKER_BYTES:
        return {"status": "invalid", "detail": "active index marker bytes are not polyctl-project-v1"}
    return {"status": "canonical", "mode": mode, "oid": oid}


def _head_project_marker(root):
    head = _hook_git(root, "rev-parse", "--verify", "--quiet", "HEAD")
    if head.returncode:
        if head.returncode == 1 and not head.stdout and not head.stderr:
            return {"status": "absent", "unborn": True}
        detail = head.stderr.decode(UTF8, "replace").strip()[:160]
        return {
            "status": "unknown",
            "detail": "HEAD marker query failed: "
                      + (detail or f"git exit {head.returncode}"),
        }
    result = _hook_git(root, "ls-tree", "-z", "HEAD", "--", PROJECT_MARKER)
    if result.returncode:
        detail = result.stderr.decode(UTF8, "replace").strip()[:160]
        return {
            "status": "unknown",
            "detail": "HEAD marker query failed: "
                      + (detail or f"git exit {result.returncode}"),
        }
    rows = [row for row in result.stdout.split(b"\0") if row]
    if not rows:
        return {"status": "absent"}
    if len(rows) != 1 or b"\t" not in rows[0]:
        return {"status": "invalid", "detail": "HEAD marker entry is malformed"}
    metadata, path = rows[0].split(b"\t", 1)
    fields = metadata.split()
    if len(fields) != 3 or path != PROJECT_MARKER.encode("ascii"):
        return {"status": "invalid", "detail": "HEAD marker entry is malformed"}
    try:
        mode = fields[0].decode("ascii")
        kind = fields[1].decode("ascii")
        oid = fields[2].decode("ascii")
    except UnicodeError:
        return {"status": "invalid", "detail": "HEAD marker entry is not ASCII"}
    if kind != "blob" or mode not in ("100644", "100755"):
        return {"status": "invalid", "detail": f"HEAD marker has type/mode {kind}/{mode}"}
    data, error = _marker_blob(root, oid, None)
    if error:
        return {"status": "unknown", "detail": "HEAD marker blob is unreadable: " + error}
    if data != PROJECT_MARKER_BYTES:
        return {"status": "invalid", "detail": "HEAD marker bytes are not polyctl-project-v1"}
    return {"status": "canonical", "mode": mode, "oid": oid}


def _project_config_problem(root):
    """The marker is authority; validate the bounded local state it activates."""
    return A.project_config_document(root)["problem"]


def _worktree_marker_forms():
    """The working-tree bytes that are the marker: exactly its bytes, and on Windows their CRLF checkout.

    Git for Windows checks text out with CRLF (core.autocrlf=true is its default), so a
    Windows clone of an enrolled repository holds polyctl-project-v1 and CRLF, and `polyctl init`
    refused the marker Git had just checked out (#71). Enrollment is measured from the
    blobs in HEAD and the active index alone, which that same Git stores as the exact
    bytes, and stays exact; only this working-tree read accepts the one translation,
    of the whole marker, and only where the platform makes it.
    """
    if os.name == "nt":
        return (PROJECT_MARKER_BYTES, PROJECT_MARKER_BYTES.replace(b"\n", b"\r\n"))
    return (PROJECT_MARKER_BYTES,)


def _worktree_project_marker_document(root):
    """Read one bounded marker snapshot whose fingerprint detects replacement."""
    import stat

    path = os.path.join(root, PROJECT_MARKER)
    try:
        listed = os.lstat(path)
    except FileNotFoundError as exc:
        return {
            "exists": False,
            "fingerprint": ("absent",),
            "problem": f"{PROJECT_MARKER} is missing or unreadable ({exc})",
        }
    except OSError as exc:
        return {
            "exists": True,
            "fingerprint": ("unreadable", type(exc).__name__, exc.errno),
            "problem": f"{PROJECT_MARKER} is missing or unreadable ({exc})",
        }
    if not stat.S_ISREG(listed.st_mode) or os.path.islink(path):
        return {
            "exists": True,
            "fingerprint": (
                "not-regular", listed.st_dev, listed.st_ino, listed.st_mode
            ),
            "problem": f"{PROJECT_MARKER} is not a regular file",
        }
    forms = _worktree_marker_forms()
    try:
        with open(path, "rb") as fh:
            opened = os.fstat(fh.fileno())
            # One byte past the longest accepted form, so a longer file never reads as one.
            data = fh.read(max(len(form) for form in forms) + 1)
            finished = os.fstat(fh.fileno())
    except OSError as exc:
        return {
            "exists": True,
            "fingerprint": ("unreadable", type(exc).__name__, exc.errno),
            "problem": f"{PROJECT_MARKER} is unreadable ({exc})",
        }

    def identity(value):
        return (
            value.st_dev,
            value.st_ino,
            value.st_mode,
            value.st_size,
            getattr(value, "st_mtime_ns", int(value.st_mtime * 1_000_000_000)),
            # Last, so that Windows can compare a path's stat with a handle's without it (below).
            getattr(value, "st_ctime_ns", int(value.st_ctime * 1_000_000_000)),
        )

    listed_identity = identity(listed)
    opened_identity = identity(opened)
    finished_identity = identity(finished)
    fingerprint = ("regular", finished_identity, data)
    # CPython 3.12 and later on Windows read two clocks into st_ctime: a path's stat reports when the
    # file was created, a handle's when its metadata last changed. They agree only while nothing
    # changed after creation, so init refused the marker it had just written and the one a clone
    # checked out (#71). There the path and the handle are one file when every other field agrees;
    # the handle's two readings, and so the fingerprint, still compare st_ctime.
    across = slice(None, -1) if os.name == "nt" else slice(None)
    if listed_identity[across] != opened_identity[across]:
        return {
            "exists": True,
            "fingerprint": fingerprint,
            "problem": f"{PROJECT_MARKER} changed before it could be read",
        }
    if opened_identity != finished_identity:
        return {
            "exists": True,
            "fingerprint": fingerprint,
            "problem": f"{PROJECT_MARKER} changed while it was being read",
        }
    if data not in forms:
        return {
            "exists": True,
            "fingerprint": fingerprint,
            "problem": f"{PROJECT_MARKER} bytes are not polyctl-project-v1",
        }
    return {"exists": True, "fingerprint": fingerprint, "problem": None}


def _worktree_project_marker_problem(root):
    return _worktree_project_marker_document(root)["problem"]


def _legacy_enrollment(root):
    """A project set up before .polyctl-project existed stays governed by its config.

    The tracked marker is the right authority for a new project and for a
    deliberate two-phase removal, and it left one case out: a project initialised
    before the marker existed. That project has a real .polyctl/config.json, an
    enforcing commit hook, and no marker anywhere in its history. Calling it
    uninitialised turns its hook into a silent pass the moment the tool is
    upgraded, which is the fail-open the marker was introduced to close.

    Two neighbours must stay unenforced and are told apart here: an incidental
    .polyctl/ directory has no config, and a completed removal has a commit in HEAD's
    history that touched the marker. A shallow clone that lost the removal commit
    reads as legacy, which errs on the enforcing side. Returns None when the
    project is not legacy.

    A project whose marker `polyctl init` wrote and nobody has staged yet measures the
    same, so the detail states what is measured rather than how the project came
    to be, and names the one command that adopts either (INIT-ADOPTION).
    """
    if not os.path.lexists(os.path.join(root, ".polyctl", "config.json")):
        return None
    head = _hook_git(root, "rev-parse", "--verify", "--quiet", "HEAD")
    if head.returncode == 0:
        touched = _hook_git(root, "rev-list", "-n", "1", "HEAD", "--", PROJECT_MARKER)
        if touched.returncode:
            detail = touched.stderr.decode(UTF8, "replace").strip()[:160]
            return _unknown_project_enrollment(
                f"cannot read {PROJECT_MARKER} history: " + (detail or f"git exit {touched.returncode}"))
        if touched.stdout.strip():
            return None
    elif head.returncode != 1 or head.stdout or head.stderr:
        detail = head.stderr.decode(UTF8, "replace").strip()[:160]
        return _unknown_project_enrollment("HEAD query failed: " + (detail or f"git exit {head.returncode}"))
    problem = _project_config_problem(root)
    if problem:
        return {
            "state": "broken",
            "detail": f"this project has polyctl state but it is unreadable: {problem}",
        }
    return {
        "state": "legacy",
        "detail": (
            f"no {PROJECT_MARKER} has ever been tracked here, so .polyctl/config.json governs "
            f"commits — {PROJECT_ADOPT_HINT}"
        ),
        "source": None,
        "marker": None,
    }


def _unknown_project_enrollment(problem, **evidence):
    """An unanswered enrollment question permits no enrollment or hook writes."""
    return dict(evidence, state="broken", unknown=True, recordable=False,
                detail=f"enrollment is unknown: {problem}")


def _project_enrollment(root, index_file=None):
    """Measure the tracked marker in the active index and HEAD, then local state.

    The active index wins when it has an entry, so a malformed staged replacement
    cannot disable a canonical HEAD marker.  An absent index entry still consults
    HEAD, which keeps enforcement active while an authorized marker deletion is
    staged.  A canonical staged marker permits first adoption before the first
    marker-bearing commit, including on an unborn branch. With neither marker,
    consult history across all refs and this machine's record before deciding.
    Failed queries are unknown and permit no writes; a missing index or unborn
    HEAD is known absent. Recording pre-marker state would wedge its adoption.
    """
    root = os.path.abspath(root)
    redirected = _commit_repository_binding(root)
    if redirected is not None:
        # A `.git` planted in the project would move every query below to another repository, so this is
        # measured before the marker is read. Unlike a broken enrolled repository, a redirect supplies no
        # evidence of enrollment and must cause no record to be written in either repository (NESTED-GIT).
        return {"state": "redirected", "detail": redirected}
    try:
        indexed = _index_project_marker(root, index_file=index_file)
        headed = _head_project_marker(root)
    except _HookResolutionError as exc:
        return _unknown_project_enrollment(str(exc))

    for measured in (indexed, headed):
        if measured["status"] == "unknown":
            return _unknown_project_enrollment(measured["detail"], index=indexed, head=headed)

    # A marker that is there but not the marker still names the project, and the current hook goes on to polyctl
    # there, which refuses: the index and HEAD are kept so `polyctl hooks install` can tell that from a project where
    # no marker is tracked, which the hook stands aside in (TRIAGE-HIGHS).
    if indexed["status"] == "invalid":
        return {"state": "broken", "detail": _project_refusal(indexed["detail"]),
                "index": indexed, "head": headed, "recordable": True}
    if indexed["status"] == "canonical":
        source, marker = "index", indexed
    elif headed["status"] == "invalid":
        return {"state": "broken", "detail": _project_refusal(headed["detail"]),
                "index": indexed, "head": headed, "recordable": True}
    elif headed["status"] == "canonical":
        source, marker = "head", headed
    else:
        # Absence in this index and HEAD is not absence from the repository.
        # Only a completed removal in this branch's history retires enrollment;
        # an orphan or a branch made before enrollment must consult every ref and
        # then the machine record, which survives deletion of those refs.
        try:
            tracked = _hook_git(root, "log", "--all", "-1", "--format=%H", "--", PROJECT_MARKER)
            if tracked.returncode:
                detail = tracked.stderr.decode(UTF8, "replace").strip()[:160]
                return _unknown_project_enrollment(
                    f"cannot read {PROJECT_MARKER} history across all refs: "
                    + (detail or f"git exit {tracked.returncode}"), index=indexed, head=headed)
            removed = False
            if not headed.get("unborn"):
                touched = _hook_git(root, "rev-list", "-n", "1", "HEAD", "--", PROJECT_MARKER)
                if touched.returncode:
                    detail = touched.stderr.decode(UTF8, "replace").strip()[:160]
                    return _unknown_project_enrollment(
                        f"cannot read {PROJECT_MARKER} history: " + (detail or f"git exit {touched.returncode}"),
                        index=indexed, head=headed)
                removed = bool(touched.stdout.strip())
        except _HookResolutionError as exc:
            return _unknown_project_enrollment(f"cannot read {PROJECT_MARKER} history: {exc}",
                                               index=indexed, head=headed)
        recorded = A.enrollment_record(root)
        if recorded is not None and recorded.get("unreadable"):
            return _unknown_project_enrollment(
                f"machine enrollment record cannot be read: {recorded['unreadable']}", index=indexed, head=headed)
        if not removed and (tracked.stdout.strip() or recorded is not None):
            branch = ("this branch is not born yet and stages no marker" if headed.get("unborn") else
                      f"this branch tracks no {PROJECT_MARKER} and descends from no commit that did")
            if tracked.stdout.strip():
                why = f"{branch}, but the repository's history tracks {PROJECT_MARKER} on another branch"
            else:
                why = f"{branch}, but this machine recorded the project as enrolled"
            why += (": commit the marker on this branch, or switch back" if headed.get("unborn") else
                    ": a branch made from before the marker's commit - commit the marker on it, or switch back")
            return {"state": "broken", "detail": _project_refusal(why),
                    "index": indexed, "head": headed, "recordable": True}
        try:
            legacy = _legacy_enrollment(root)
        except _HookResolutionError as exc:
            return _unknown_project_enrollment(str(exc), index=indexed, head=headed)
        if legacy is not None:
            legacy.update({"index": indexed, "head": headed})
            return legacy
        return {
            "state": "uninitialized",
            "detail": f"no canonical {PROJECT_MARKER} exists in HEAD or the active index",
            "index": indexed,
            "head": headed,
        }

    problem = _project_config_problem(root)
    if problem:
        return {
            "state": "broken", "detail": _project_refusal(problem),
            "source": source, "marker": marker, "recordable": True,
            "index": indexed, "head": headed,
        }
    return {
        "state": "enrolled", "detail": f"canonical {PROJECT_MARKER} via {source}",
        "source": source, "marker": marker, "recordable": True,
        "index": indexed, "head": headed,
    }


def _commit_hook_probe_response(root):
    """Refuse a nonce-bound synthetic index without touching the object store.

    The execution probe reaches this branch through Git's own hook runner.  It
    stages one gitlink in a temporary index, pointing at the existing HEAD
    commit, so validating the challenge needs no ``write-tree`` and leaves no
    loose object behind.  All four namespaced challenge fields must be present
    before this branch activates, so a partial inherited environment cannot
    intercept a real commit.  The namespaced index must also bind exactly to
    Git's active index.  Once active, a missing index or malformed challenge
    fails closed without emitting the success marker the parent process
    requires.
    """
    nonce = os.environ.get("POLYCTL_HOOK_PROBE_NONCE")
    path = os.environ.get("POLYCTL_HOOK_PROBE_PATH")
    head = os.environ.get("POLYCTL_HOOK_PROBE_HEAD")
    probe_index = os.environ.get("POLYCTL_HOOK_PROBE_INDEX")
    index = os.environ.get("GIT_INDEX_FILE")
    challenge = (nonce, path, head, probe_index)
    if any(value is None for value in challenge):
        return None

    values = challenge + (index,)
    problem = None
    if not all(values):
        problem = "incomplete hook execution challenge"
    elif len(nonce) != 32 or any(ch not in "0123456789abcdef" for ch in nonce):
        problem = "invalid hook execution challenge nonce"
    elif path != ".polyctl-hook-probe-" + nonce:
        problem = "hook execution challenge path does not match its nonce"
    elif len(head) not in (40, 64) or any(ch not in "0123456789abcdef" for ch in head):
        problem = "invalid hook execution challenge object"
    elif not os.path.isabs(index):
        problem = "hook execution challenge index is not absolute"
    elif probe_index != index:
        problem = "hook execution challenge index does not match Git's active index"

    if problem is None:
        try:
            measured = _hook_git(
                root, "ls-files", "--stage", "-z", "--", path,
                extra_env={"GIT_INDEX_FILE": index},
            )
        except _HookResolutionError as exc:
            problem = f"cannot inspect hook execution challenge: {exc}"
        else:
            expected = f"160000 {head} 0\t{path}\0".encode("ascii")
            if measured.returncode or measured.stdout != expected:
                problem = "hook execution challenge does not match the synthetic index"

    print(f"{C['red']}{C['b']}COMMIT REFUSED{C['reset']}")
    if problem is not None:
        print(f"  {C['red']}·{C['reset']} {problem}")
    else:
        print(f"POLYCTL-HOOK-PROBE-REFUSED {nonce} {head} {path}")
    return 1


def _message_bytes(root, message, file):
    """The message polyctl commit was given, as the bytes git would have read (COMMIT-TRAILER).

    `-m` as its argument reached git; `-F -` from standard input; any other `-F` from the file, read
    where git read it: from the project root, where polyctl runs git.
    """
    if message:
        return os.fsencode(message)
    if file == "-":
        return sys.stdin.buffer.read()
    with open(os.path.join(root, file), "rb") as fh:
        return fh.read()


def _cmd_commit_bare(cfg, args):
    """Commit the staged candidate in the one form a tool grant can safely allow (#58).

    A grant of `git commit:*` is a grant of `git commit --no-verify`, the flag that
    skips the only commit-time enforcement. This takes a message and nothing else and
    runs the same authority check the pre-commit hook runs, so a deleted or redirected
    hook does not skip it.

    The message ends with the grant that check held the index to, as git trailers
    (COMMIT-TRAILER): the grant stays in this checkout's ledger while the commit
    leaves it, so the commit names its own authority wherever it goes, and
    `polyctl commit-check --range` holds it to that. A message that already ends with
    Polyctl- trailers is refused, not rewritten: they could only be another commit's,
    copied with its message, or typed by hand, and polyctl does not edit what a person
    wrote into a claim it did not make.

    What lands is the tree the grant bound, on the commit it was built on, and nothing
    else (LEADS-GATE). `git commit` read the index again once its hooks returned, so a
    path staged in between - by another process, by a hook into the index Git handed
    it, or written into a copy of the index - landed inside the granted commit; the
    branch could be switched under it; and the hooks it ran were files an implementer
    can edit where a repository keeps them in its tree, run as the person committing.
    So polyctl writes the commit itself, `git commit-tree` of the granted tree on the granted
    commit, and moves the branch from that commit only, compared and swapped; no hook
    runs. A path staged after the check stays staged, uncommitted. A project polyctl does not
    govern passes the check with no grant, and `git commit` commits it as before.
    """
    if project_mode(cfg) == "lite":
        print(
            f"{C['red']}commit refused{C['reset']}: there is no gate to commit through in lite mode "
            f"({ENFORCEMENT_OFF_LITE} — nothing is enforced; switch to full mode with `polyctl mode full`)"
        )
        return 1
    message, file = getattr(args, "message", None), getattr(args, "file", None)
    if message is not None and file is not None:
        print("polyctl commit takes exactly one of -m MESSAGE or -F FILE")
        return 2
    if not (file or str(message or "").strip()):
        # An empty message was told it had given both or neither (GRANTS-AUDIT-2).
        print("polyctl commit needs a message: -m MESSAGE with text in it, or -F FILE")
        return 2
    from types import SimpleNamespace
    check = SimpleNamespace()
    code = cmd_commit_check(cfg, check)
    if code:
        return code
    grant = getattr(check, "granted", None)
    if grant is None:
        # A project polyctl does not govern passes the check with no grant, and its commit stays git's alone.
        return _git_commit(cfg, message, file)
    return _commit_the_grant(cfg, grant, message, file)


def _git_commit(cfg, message, file):
    """`git commit` with the message polyctl commit was given, for a project polyctl does not govern: its exit code."""
    import subprocess
    env = {name: value for name, value in os.environ.items()
           if not name.startswith(("GIT_CONFIG", "GIT_DIR", "GIT_WORK_TREE"))}
    source = ["-m", message] if message else ["-F", file]
    # The git polyctl measures with, never one Windows finds in the current directory first (WINDOWS-NO-CWD-EXEC).
    return subprocess.run([A.git_binary(), "commit", *source], cwd=cfg["root"], env=env).returncode


def _plumbing(root, *args, data=None, timeout=60):
    """One git command `polyctl commit` writes with: no hook runs - core.hooksPath names no directory, so neither the
    reference-transaction hook nor any other is found - and no repository binding is inherited (LEADS-GATE)."""
    env = _hook_git_env()
    try:
        return A.run_as_group([A.git_binary(), "-c", f"core.hooksPath={os.devnull}", "-C", str(root), *args],
                              timeout, env=env, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _HookResolutionError(f"git {args[0]} failed: {' '.join(str(exc).split())[:160]}") from exc


def _plumbing_out(root, *args, data=None):
    done = _plumbing(root, *args, data=data)
    if done.returncode:
        detail = done.stderr.decode(UTF8, "replace").strip()[:200] or f"git exit {done.returncode}"
        raise _HookResolutionError(f"git {args[0]}: {detail}")
    return done.stdout


def _branch_before(root):
    """(the ref HEAD names, or HEAD where it is detached; the commit it points at, or None on a branch not born yet):
    the ref `polyctl commit` moves, and the commit it moves it from (LEADS-GATE)."""
    named = _hook_git(root, "symbolic-ref", "-q", "HEAD")
    ref = named.stdout.decode(UTF8, "replace").strip() if named.returncode == 0 else "HEAD"
    head = _hook_git(root, "rev-parse", "--verify", "-q", "HEAD")
    if head.returncode and (head.stdout or head.stderr):
        raise _HookResolutionError(head.stderr.decode(UTF8, "replace").strip()[:160] or f"git exit {head.returncode}")
    return ref, (head.stdout.decode("ascii", "replace").strip() or None) if head.returncode == 0 else None


# What `git commit` would have finished: polyctl commit finishes none of it, and sends it back to git (LEADS-GATE). A merge
# is no grant's - a grant binds one parent - so a lane lands squashed, as one commit on one parent.
_IN_PROGRESS = (("MERGE_HEAD", "a merge", "polyctl lands no merge: git merge --abort, then git merge --squash, which "
                 "stages the lane as one candidate to verify, review and grant as any"),
                ("CHERRY_PICK_HEAD", "a cherry-pick", "git cherry-pick --quit"),
                ("REVERT_HEAD", "a revert", "git revert --quit"),
                ("rebase-merge", "a rebase", "git rebase --abort, or finish it"),
                ("rebase-apply", "a rebase or git am", "git rebase --abort or git am --abort, or finish it"))


def _git_path(root, name):
    return os.path.join(root, os.fsdecode(_plumbing_out(root, "rev-parse", "--git-path", name).strip()))


def _cleaned_message(root, data):
    """The message as `git commit -F` would have cleaned it, by `commit.cleanup`: verbatim left as it is, strip
    without its comment lines, anything else without trailing space, runs of blank lines or blank ends."""
    done = _plumbing(root, "config", "--get", "commit.cleanup")
    mode = done.stdout.decode(UTF8, "replace").strip().lower() if done.returncode == 0 else ""
    if mode == "verbatim":
        return data
    return _plumbing_out(root, "stripspace", *(["--strip-comments"] if mode == "strip" else []), data=data)


def _commit_the_grant(cfg, grant, message, file):
    """Write the granted tree as a commit on the granted commit, and move the branch from that commit to it: the exit
    code (LEADS-GATE)."""
    root = cfg["root"]

    def refused(why, code=1):
        print(f"{C['red']}{C['b']}COMMIT REFUSED{C['reset']}\n  {C['red']}·{C['reset']} {why}")
        return code

    try:
        trailers = A.grant_trailers(grant)
    except ValueError as exc:
        return refused(exc)
    try:
        text = _message_bytes(root, message, file).decode(UTF8, "surrogateescape")
        data = A.with_trailers(text, trailers).encode(UTF8, "surrogateescape")
    except OSError as exc:
        print(f"polyctl commit cannot read the message file {file}: {exc}")
        return 2
    except ValueError as exc:
        return refused(exc, 2)
    candidate = grant.get("candidate") or {}
    tree, head = candidate.get("index_tree"), candidate.get("head")
    try:
        ref, old = _branch_before(root)
        shown = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
        if not old or old != head:
            return refused(f"{shown} points at {(old or 'no commit')[:12]}, not at {str(head)[:12]}, the commit the "
                           "grant was built on: nothing was committed")
        for name, what, how in _IN_PROGRESS:
            if os.path.lexists(_git_path(root, name)):
                return refused(f"{what} is in progress, which polyctl commit does not finish - {how}, then polyctl commit "
                               "again")
        cleaned = _cleaned_message(root, data)
        if not cleaned.strip():
            return refused("the message is empty once cleaned as git commit cleans one")
        sign = _plumbing(root, "config", "--type=bool", "--get", "commit.gpgSign")
        if sign.returncode not in (0, 1):
            # Git refuses a commit whose commit.gpgSign it cannot read as a boolean; so does polyctl, rather than read it
            # as unset and write the commit unsigned (LEADS-GATE).
            return refused("commit.gpgSign cannot be read: "
                           + (sign.stderr.decode(UTF8, "replace").strip()[:160] or f"git exit {sign.returncode}"))
        signed = sign.returncode == 0 and sign.stdout.strip() == b"true"
        made = _plumbing_out(root, "commit-tree", *(["-S"] if signed else []), tree, "-p", old, data=cleaned)
        made = made.decode("ascii", "replace").strip()
        if _plumbing_out(root, "rev-parse", "--verify", f"{made}^{{tree}}").decode("ascii").strip() != tree:
            return refused(f"the commit written, {made[:12]}, does not hold the granted tree {tree[:12]}")
        subject = cleaned.decode(UTF8, "replace").split("\n", 1)[0]
        moved = _plumbing(root, "update-ref", "-m", f"commit: {subject}", ref, made, old)
        if moved.returncode:
            detail = moved.stderr.decode(UTF8, "replace").strip()[:200]
            return refused(f"{shown} moved while polyctl commit ran, so it was left where it is and nothing landed: "
                           f"{detail}")
    except _HookResolutionError as exc:
        return refused(exc)
    print(f"[{shown} {made[:7]}] {subject}")
    try:
        now = _hook_git(root, "symbolic-ref", "-q", "HEAD")
        named = now.stdout.decode(UTF8, "replace").strip() if now.returncode == 0 else "HEAD"
        if named != ref:
            # Switched while polyctl commit ran: the commit is on the branch the grant was made on, which is not the one
            # checked out now (LEADS-GATE).
            print(f"  {C['yellow']}·{C['reset']} HEAD was switched while polyctl commit ran: the commit is on {shown}, "
                  f"and {named} is checked out now")
    except _HookResolutionError:
        pass
    try:
        stat = _plumbing(root, "diff", "--no-ext-diff", "--no-textconv", "--shortstat", old, made)
        if stat.returncode == 0 and stat.stdout.strip():
            print(stat.stdout.decode(UTF8, "replace").rstrip())
    except _HookResolutionError:
        pass
    return 0


def _commit_range_check(cfg, args):
    """Hold each landed commit of a revision range to the grant its Polyctl- trailers name (COMMIT-TRAILER).

    What `polyctl commit-check --range` runs, CI among its callers: read-only, and in a clone with no .polyctl/ it
    judges by tree alone. Exit 0 when every commit it checked matches, 1 naming each that does not, 2
    when the range cannot be read. Requiring it is a person's step, a repository ruleset, never polyctl's.
    """
    spec = args.range
    # A range is held to the same ancestor enrollment evidence as a staged check, even without a hook's
    # POLYCTL_COMMIT_TOP; a planted `.git` must not substitute the history being judged (NESTED-GIT).
    redirected = _commit_repository_binding(cfg["root"])
    if redirected is not None:
        print(f"{C['red']}cannot check {spec}{C['reset']}: {redirected}")
        return 2
    try:
        audit = A.trailer_audit(cfg["root"], spec, since_first=bool(getattr(args, "since_first_trailer", False)))
    except (ValueError, RuntimeError) as exc:
        print(f"{C['red']}cannot check {spec}{C['reset']}: {exc}")
        return 2
    if audit["unreadable"]:
        print(f"{C['red']}cannot check {spec}{C['reset']}: the authority ledger cannot be read: "
              f"{audit['unreadable']}")
        return 2
    commits = audit["commits"]
    if not commits:
        print(f"no commits in {spec}")
        return 0
    checked = [commit for commit in commits if not commit["exempt"]]
    failing = [commit for commit in checked if commit["problems"]]
    for commit in commits:
        sha = commit["sha"][:12]
        if commit["problems"]:
            print(f"  {C['red']}NO MATCH{C['reset']}  {sha}  {'; '.join(commit['problems'])}")
        elif not commit["exempt"]:
            record = {None: "", True: " · on record", False: " · not in this checkout's ledger"}[commit["on_record"]]
            print(f"  {C['green']}matches{C['reset']}   {sha}  {commit['grant']} · tree {commit['tree'][:12]}{record}")
    exempt = sum(1 for commit in commits if commit["exempt"])
    if exempt:
        why = (f"older than {audit['first'][:12]}, the first commit carrying Polyctl- trailers" if audit["first"]
               else f"no commit in the history of {audit['end']} carries Polyctl- trailers yet")
        print(f"  {C['dim']}{exempt} commit(s) not checked: {why}{C['reset']}")
    if not audit["ledger"]:
        print(f"  {C['dim']}checked by tree alone: this checkout keeps no authority ledger{C['reset']}")
    if failing:
        print(f"{C['red']}{C['b']}TRAILERS DO NOT MATCH{C['reset']}  {len(failing)} of {len(checked)} commit(s) "
              f"in {spec}: " + ", ".join(commit["sha"][:12] for commit in failing))
        return 1
    print(f"{C['green']}{C['b']}TRAILERS MATCH{C['reset']}  {len(checked)} commit(s) checked in {spec}")
    return 0


def cmd_commit_check(cfg, args):
    """Pin every Git measurement for the check before enrollment or grant validation begins (NESTED-GIT)."""
    spec = getattr(args, "range", None)
    if spec is None and getattr(args, "since_first_trailer", False):
        print("polyctl commit-check: --since-first-trailer goes with --range")
        return 2
    root = cfg["root"]
    try:
        top = _project_repository_top(root) or _repository_identity(root)[0]
        git_dir = _hook_real(top, _hook_output_path(
            _hook_git(top, "rev-parse", "--absolute-git-dir", bound=False), "--absolute-git-dir"))
        extra, problem = _project_index_env(root)
        if problem:
            raise _HookResolutionError(problem)
        index = (extra or {}).get("GIT_INDEX_FILE") or os.path.join(git_dir, "index")
        with A.bound_git_repository(top, git_dir, index):
            return _bound_commit_check(cfg, args)
    except _HookResolutionError as exc:
        if spec is not None:
            print(f"{C['red']}cannot check {spec}{C['reset']}: cannot bind the repository: {exc}; "
                  "repair its .git and try again")
            return 2
        print(f"{C['red']}{C['b']}COMMIT REFUSED{C['reset']}: enrollment is unknown: "
              f"cannot bind the repository: {exc}; repair the query failure and try again")
        return 1


def _coordination_commit_check(root, cfg, args, enrollment, candidate, grant, reasons):
    """Revalidate a coordination grant against the active index for `commit-check` (COORDINATION-COMMIT)."""
    reasons = list(reasons)
    if candidate is not None and candidate["changed_paths"] and not A.coordination_candidate(candidate, cfg):
        try:
            reasons.extend(A.candidate_issue_messages(
                A.candidate_worktree_issues(root, cfg, candidate)
            ))
        except Exception as exc:
            reasons.append(f"cannot measure the staged candidate: {exc}")
        reasons.append("coordination grant covers only coordination paths")
    if candidate is not None:
        try:
            unstaged = _unstaged_coordination_paths(root, candidate)
        except Exception as exc:
            reasons.append(f"cannot measure unstaged coordination paths: {exc}")
        else:
            if unstaged:
                reasons.append(
                    f"unstaged changes on staged coordination path(s) ({', '.join(unstaged)}) — "
                    "stage or revert them so what is checked is what lands"
                )
    try:
        unseen = A.unseen_harness_config(root)
    except Exception as exc:
        reasons.append(f"cannot measure harness configuration changes: {exc}")
    else:
        if unseen:
            reasons.append(
                f"unseen harness configuration ({A.harness_config_line(unseen)}) cannot ride a coordination grant — "
                "run `polyctl harness seen --ask` first"
            )
    if grant.get("schema") != 2:
        reasons.append("latest grant predates index-candidate binding")
    if candidate is not None and grant.get("candidate") != candidate:
        reasons.append("latest grant does not match the current index candidate")
    stored_scope = grant.get("scope")
    if not isinstance(stored_scope, dict):
        reasons.append("latest grant has no valid candidate scope")
    elif candidate is not None:
        paths = stored_scope.get("paths")
        if not isinstance(paths, list):
            reasons.append("latest grant has no valid candidate scope paths")
        else:
            try:
                current_scope = A.candidate_scope(candidate, paths)
            except (TypeError, ValueError) as exc:
                reasons.append(f"latest grant has an invalid candidate scope: {exc}")
            else:
                if current_scope["outside_paths"]:
                    reasons.append(
                        "staged paths fall outside the granted scope: "
                        + ", ".join(current_scope["outside_paths"])
                    )
                if stored_scope != current_scope:
                    reasons.append("latest grant scope does not exactly match the current candidate")
    coord = grant.get("coordination")
    by = (coord.get("by") if isinstance(coord, dict) else None) or grant.get("by") or ""
    by = by.strip() if isinstance(by, str) else ""
    if not by or not by.isprintable() or len(by) > 80:
        reasons.append("coordination grant records no valid --by person")
    elif by.lower() in _agent_names(cfg):
        reasons.append(f"coordination grant --by names an agent or a role ({by})")
    try:
        A.grant_trailers(grant)
    except ValueError as exc:
        reasons.append(str(exc))
    try:
        held = A.hold_state(root)
    except Exception as exc:
        reasons.append(f"cannot validate project hold state: {exc}")
    else:
        if held:
            reasons.append(f"project is held by {held.get('by')}: {held.get('reason', '')}")
    try:
        urgent = A.urgent_messages(root, cfg)
    except Exception as exc:
        reasons.append(f"cannot validate urgent messages: {exc}")
    else:
        for message in urgent:
            reasons.append(
                f"urgent message unacknowledged: {message['id']} — {message['title']}"
            )
    redirected = _commit_repository_binding(root)
    if redirected:
        reasons.append(redirected)
    if reasons:
        print(f"{C['red']}{C['b']}COMMIT REFUSED{C['reset']}")
        for reason in reasons:
            print(f"  {C['red']}·{C['reset']} {A.shown_text(reason)}")
        if enrollment["state"] == "legacy":
            print(f"  {C['dim']}{enrollment['detail']}{C['reset']}")
        return 1
    token = grant.get("token") or "recorded grant"
    print(f"{C['green']}{C['b']}AUTHORIZED{C['reset']}  {candidate['index_tree']} · {token}")
    args.granted = grant
    return 0


def _bound_commit_check(cfg, args):
    """Revalidate the latest persisted grant against Git's exact active index.

    With --range it checks landed commits instead (COMMIT-TRAILER), before anything reads the
    project's enrollment: a clone in CI holds the tracked marker and no .polyctl/.
    """
    if getattr(args, "range", None) is not None:
        return _commit_range_check(cfg, args)
    root = cfg["root"]
    enrollment = _project_enrollment(root)
    if enrollment["state"] == "uninitialized":
        return 0
    if enrollment["state"] == "redirected":
        print(f"{C['red']}{C['b']}COMMIT REFUSED{C['reset']}")
        print(f"  {C['red']}·{C['reset']} {enrollment['detail']}")
        return 1
    if enrollment["state"] == "broken":
        # Malformed but positively read enrollment remains recordable. An unanswered
        # query supplies no such evidence and must leave the repository untouched.
        unkept = (A.record_enrollment(_project_repository_top(root) or root)
                  if enrollment.get("recordable") else None)
        print(f"{C['red']}{C['b']}COMMIT REFUSED{C['reset']}")
        print(f"  {C['red']}·{C['reset']} {enrollment['detail']}")
        if unkept:
            print(f"  {C['red']}·{C['reset']} this machine cannot record that the project is enrolled either, and a "
                  f"branch not born yet would read as a new repository's: {unkept}")
        return 1
    probe_code = _commit_hook_probe_response(root)
    if probe_code is not None:
        return probe_code
    if project_mode(dict(A.load_config(root), root=root)) == "lite":
        return 0
    # On the hook path writes use its top, never the project: a .git planted after the binding check must
    # not redirect the enrollment record into another repository (NESTED-GIT).
    # Kept outside the tree, for a branch not born yet to ask where no ref tracks the marker any more; a proof that
    # the hook runs records nothing (LEADS-GATE).
    unkept = (A.record_enrollment(_project_repository_top(root) or root)
              if enrollment.get("recordable") else None)
    if unkept:
        print(f"{C['red']}{C['b']}COMMIT REFUSED{C['reset']}")
        print(f"  {C['red']}·{C['reset']} this machine cannot record that the project is enrolled, and a branch not "
              f"born yet would read as a new repository's: {unkept}")
        return 1
    reasons = []
    candidate = None
    try:
        candidate = A.index_candidate(root)
        if not candidate["changed_paths"]:
            reasons.append("no staged candidate")
    except Exception as exc:
        reasons.append(f"cannot measure the staged candidate: {exc}")

    grant = None
    try:
        grant = A.latest_authority_decision(root)
    except Exception as exc:
        reasons.append(f"authority ledger is unreadable: {exc}")
    if grant and grant.get("granted") is True and grant.get("coordination"):
        return _coordination_commit_check(root, cfg, args, enrollment, candidate, grant, reasons)

    try:
        work_profile = A.active_work_profile(cfg)
    except ValueError as exc:
        print(f"COMMIT REFUSED: {exc}")
        return 1
    reasons.extend(A.slice_type_authority_problems(root))
    if grant and not A.work_profile_matches(grant, work_profile):
        reasons.append("slice work type changed since the grant; verify, review and request authority again")

    authors, said = [], []
    if candidate is not None and grant and grant.get("granted") is True:
        try:
            authors, said = _candidate_authors(cfg, candidate, grant.get("authorship"))
        except Exception as exc:
            reasons.append(f"the record of who wrote the candidate cannot be read: {exc}")
        else:
            if grant.get("candidate") == candidate and authors != _stated(grant.get("authorship")):
                reasons.append("another author of the candidate was stated since the grant — run `polyctl commit-ok` again")
    strict = M.is_strict(cfg)
    matrix_resolution = None
    if strict:
        try:
            matrix_resolution = _resolve_matrix(cfg, {"authors": authors, "stated_by": said}, require_independent=False)
        except M.MatrixError as exc:
            reasons.extend("capability matrix: " + problem for problem in exc.problems)
    if candidate is not None:
        try:
            reasons.extend(A.candidate_issue_messages(
                A.candidate_worktree_issues(root, cfg, candidate)
            ))
        except Exception as exc:
            reasons.append(f"cannot measure the staged candidate: {exc}")
    if grant is None:
        if not any(reason.startswith("authority ledger is unreadable:") for reason in reasons):
            cmd_hint = ("polyctl commit-ok --by <name> --ask"
                        if candidate is not None and A.coordination_candidate(candidate, cfg)
                        else "polyctl commit-ok")
            reasons.append(f"no recorded authority decision — run `{cmd_hint}`")
    elif grant.get("granted") is not True:
        reasons.append("latest authority decision refused this commit")
    else:
        if candidate is not None and A.coordination_candidate(candidate, cfg):
            reasons.append(
                "staged candidate holds only coordination paths — "
                "grant with `polyctl commit-ok --by <name> --ask`"
            )
        if strict:
            if matrix_resolution is not None:
                reasons.extend(M.authority_problems(matrix_resolution, grant))
            elif grant.get("schema") != 3:
                reasons.append("strict mode requires a schema-3 capability-matrix grant")
        elif grant.get("schema") == 3 or grant.get("matrix") is not None:
            reasons.append(
                "capability_matrix was removed after this strict authority grant"
            )
        elif grant.get("schema") != 2:
            reasons.append("latest grant predates index-candidate binding")
        if candidate is not None and grant.get("candidate") != candidate:
            reasons.append("latest grant does not match the current index candidate")

        stored_scope = grant.get("scope")
        if not isinstance(stored_scope, dict):
            reasons.append("latest grant has no valid candidate scope")
        elif candidate is not None:
            paths = stored_scope.get("paths")
            if not isinstance(paths, list):
                reasons.append("latest grant has no valid candidate scope paths")
            else:
                try:
                    current_scope = A.candidate_scope(candidate, paths)
                except (TypeError, ValueError) as exc:
                    reasons.append(f"latest grant has an invalid candidate scope: {exc}")
                else:
                    if current_scope["outside_paths"]:
                        reasons.append(
                            "staged paths fall outside the granted scope: "
                            + ", ".join(current_scope["outside_paths"])
                        )
                    if stored_scope != current_scope:
                        reasons.append("latest grant scope does not exactly match the current candidate")

    verification = None
    try:
        verification = A.latest_verification(root)
    except Exception as exc:
        reasons.append(f"verification ledger is unreadable: {exc}")
    if verification is None:
        if not any(reason.startswith("verification ledger is unreadable:") for reason in reasons):
            reasons.append("no verification record — run `polyctl verify`")
    else:
        referenced = grant.get("verification") if grant else None
        if verification.get("id") != referenced:
            reasons.append(
                f"latest verification {verification.get('id') or '<unnamed>'} is not "
                f"the grant's referenced verification {referenced or '<missing>'}"
            )
        if verification.get("passed") is not True:
            waivable_failed, unwaivable_why = A.verification_waivable_gates(root, verification)
            wanted_gates_waiver = (grant.get("gates_waiver") or grant.get("waiver")) if grant else None
            if not waivable_failed or not wanted_gates_waiver:
                reasons.append("the grant's verification did not pass")
            else:
                try:
                    running = [item["id"] for item in A.board(root)["running"]]
                    gwaiver, gnotes = A.gates_waiver_for(
                        root, running, (candidate or {}).get("digest"),
                        failed_gates=waivable_failed, wanted=wanted_gates_waiver,
                    )
                except Exception as exc:
                    reasons.append(f"cannot validate the live gates waiver: {exc}")
                else:
                    if not gwaiver:
                        reasons.append(
                            "the grant's verification did not pass and no matching running-slice gates waiver is open"
                            + f" (the grant stood on {wanted_gates_waiver})"
                            + (f": {'; '.join(gnotes)}" if gnotes else "")
                        )
        if verification.get("candidate_ready") is not True:
            reasons.append("the grant's verification did not prove an isolated candidate")
        if candidate is not None and verification.get("candidate") != candidate:
            reasons.append("the grant's verification does not match the current index candidate")
        if A.gate_definitions_digest(root, verification.get("profile")) \
                != verification.get("gates_digest"):
            reasons.append("gate definitions changed since the grant's verification — "
                           "re-run `polyctl verify`")
        isolation_problem = _verification_isolation_problem(root, verification)
        if isolation_problem:
            reasons.append(isolation_problem)

    if verification:
        reasons.extend(A.work_profile_problems(root, work_profile, verification))
    if grant and grant.get("granted") is True:
        review_name = grant.get("review")
        if review_name:
            try:
                decision = A.candidate_review_decision(root, cfg["reviews"], candidate["digest"]) \
                    if candidate is not None else {"match": None, "problem": None}
            except Exception as exc:
                decision = {"match": None, "problem": f"review ledger is unreadable: {exc}"}
            match = decision["match"]
            if not match:
                reasons.append(f"granted review {review_name} is no longer the current approval"
                               + (f": {decision['problem']}" if decision["problem"] else ""))
            else:
                if match[0] != review_name:
                    reasons.append(
                        f"current approval is {match[0]}, not the granted review {review_name}"
                    )
                _, integrity_reasons = A.candidate_review_integrity(
                    root, candidate, match[3]
                )
                reasons.extend(f"{match[0]}: {reason}" for reason in integrity_reasons)
                reasons.extend(f"{match[0]}: {reason}" for reason in _boundary_review_refusals(root, match[3]))
                reasons.extend(f"{match[0]}: {reason}" for reason in A.criteria_refusals(match[3]))
                reasons.extend(_work_review_refusals(cfg, work_profile, match[3], matrix_resolution))
                if match[3].get("scope") != grant.get("scope"):
                    reasons.append(
                        "granted review scope does not exactly match the persisted authority grant"
                    )
                if strict and matrix_resolution is not None:
                    reasons.extend(
                        f"{match[0]}: {reason}"
                        for reason in M.review_evidence_problems(
                            matrix_resolution, match[3]
                        )
                    )
                    evidence_reviewer = match[3].get("reviewer_identity")
                    if grant.get("reviewer_identity") != evidence_reviewer:
                        reasons.append(
                            "granted reviewer identity does not match the review artifact"
                        )
                    binding = (evidence_reviewer or {}).get("binding") \
                        if isinstance(evidence_reviewer, dict) else None
                    if grant.get("reviewer") != binding:
                        reasons.append(
                            "granted reviewer binding does not match the review artifact"
                        )
        else:
            if strict and (
                grant.get("reviewer_identity") is not None
                or grant.get("reviewer") is not None
            ):
                reasons.append("review-bypassed strict grant unexpectedly names a reviewer")
            from . import features as F
            if work_profile["reviewer_families"] == 2:
                reasons.append("enterprise requires two reviewer families; a waiver cannot replace them")
            if F.enabled(cfg, "review"):
                try:
                    running = [item["id"] for item in A.board(root)["running"]]
                    # The waiver the grant stood on is the one asked; the newest one open was, and a second
                    # waiver opened for the slice since refused the grant the first had made (WAIVER-BOUND-2).
                    waiver, notes = A.review_waiver_for(
                        root, running, (candidate or {}).get("digest"), wanted=grant.get("waiver") or None
                    )
                except Exception as exc:
                    reasons.append(f"cannot validate the live review waiver: {exc}")
                else:
                    if not waiver:
                        reasons.append(
                            "review is enabled and no matching running-slice waiver is open"
                            + (f" (the grant stood on {grant['waiver']})" if grant.get("waiver") else "")
                            + (f": {'; '.join(notes)}" if notes else "")
                        )

    try:
        drift = A.plan_drift(root)
    except Exception as exc:
        reasons.append(f"cannot validate plan integrity: {exc}")
    else:
        if drift:
            reasons.append(f"plan edited after admission: {', '.join(drift)}")
    try:
        held = A.hold_state(root)
    except Exception as exc:
        reasons.append(f"cannot validate project hold state: {exc}")
    else:
        if held:
            reasons.append(f"project is held by {held.get('by')}: {held.get('reason', '')}")
    try:
        urgent = A.urgent_messages(root, cfg)
    except Exception as exc:
        reasons.append(f"cannot validate urgent messages: {exc}")
    else:
        for message in urgent:
            reasons.append(
                f"urgent message unacknowledged: {message['id']} — {message['title']}"
            )

    redirected = _commit_repository_binding(root)
    if redirected:
        reasons.append(redirected)

    if reasons:
        print(f"{C['red']}{C['b']}COMMIT REFUSED{C['reset']}")
        for reason in reasons:
            print(f"  {C['red']}·{C['reset']} {A.shown_text(reason)}")
        if enrollment["state"] == "legacy":
            print(f"  {C['dim']}{enrollment['detail']}{C['reset']}")
        return 1

    token = grant.get("token") or "recorded grant"
    print(f"{C['green']}{C['b']}AUTHORIZED{C['reset']}  {candidate['index_tree']} · {token}")
    # polyctl commit names in its message the grant held to the index here, and no other (COMMIT-TRAILER).
    args.granted = grant
    return 0
