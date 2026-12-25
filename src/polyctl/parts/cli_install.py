"""Installation: `polyctl update` and `polyctl uninstall`, so a person never has to learn how polyctl was installed (UPDATE-UNINSTALL).

A part of src/polyctl/cli.py, run in its namespace by `_part`; it is not importable on its own. What these commands
take off a machine they take the way it went on: the jobs through `_installed_jobs` and `_unschedule`, with which
`polyctl remove` takes one project's, the hooks through `_polyctl_hook_inventory` and `_hooks_uninstall`, and the MCP
entries from the files the adapters declare, where `polyctl init` merged them.
"""


# The distribution pip, pipx and uv install: pyproject.toml's [project] name. The import package and the command
# are `polyctl`; `polyctl` on PyPI is another project's (packaging/RELEASING.md).
DISTRIBUTION = "polyctl"
# How each kind of installation reads in "installed <how> at <where>".
INSTALLED_HOW = {"clone": "from a git clone", "homebrew": "with Homebrew", "pipx": "with pipx", "uv": "with uv tool",
                 "pip": "with pip"}
# The hook states that are polyctl's own bytes, whatever a target's track state: what an uninstall looks for.
POLYCTL_HOOK_STATES = ("current-local", "current-scoped", "legacy", "ambiguous-polyctl")


def _argv_text(argv):
    """An argument vector as words a person can read, and paste into a shell, exactly as it runs."""
    return " ".join(A._shell_word(str(word)) for word in argv)


def _installation(package=None, prefix=None, python=None):
    """How the polyctl running now was installed, and the commands that update and remove it.

    {kind, where, update, remove, env, missing}: kind is clone, homebrew, pipx, uv or pip, or None when it
    cannot be told; where is the clone, the keg, the environment or the site directory; update and remove are
    argument vectors (remove is None for a clone, which is deleted rather than uninstalled); env is the
    environment the update runs in, None for this one; missing names the program an update needs when it is not
    on PATH. It is the code running now that is asked about, not the first polyctl on PATH: this is its command.

    Told apart in this order, since what marks a later kind can be true of an earlier one too. A clone - the
    quickstart's symlink to bin/polyctl, or an editable install - is a src/ tree beside bin/polyctl, with git's .git
    around them. Homebrew keeps a formula's virtualenv in a keg, <prefix>/Cellar/<formula>/<version>/, which
    holds its INSTALL_RECEIPT.json, and its brew in <prefix>/bin. pipx and uv mark the environment they made with
    pipx_metadata.json and uv-receipt.toml and name it for what they installed. pip leaves the package in one of
    this interpreter's site directories; the user's one means it was given --user, and so must the upgrade be, or
    it installs a second copy beside the first.
    """
    import site
    package = os.path.realpath(package or os.path.dirname(os.path.abspath(A.__file__)))
    prefix = os.path.realpath(prefix or sys.prefix)
    python = python or sys.executable
    found = {"kind": None, "where": package, "update": None, "remove": None, "env": None, "missing": None}
    source = os.path.dirname(package)
    clone = os.path.dirname(source)
    if os.path.basename(source) == "src" and os.path.isfile(os.path.join(clone, "bin", "polyctl")) \
            and os.path.exists(os.path.join(clone, ".git")):
        # Run as polyctl's hooks run git: no repository, index or configuration the caller's environment names
        # reaches the pull, which touches the clone and nothing else.
        return dict(found, kind="clone", where=clone, env=_hook_git_env(),
                    update=[A.git_binary(), "-C", clone, "pull", "--ff-only"])
    parts = package.split(os.sep)
    if "Cellar" in parts:
        at = parts.index("Cellar")
        keg = os.sep.join(parts[:at + 3])
        if len(parts) > at + 3 and os.path.isfile(os.path.join(keg, "INSTALL_RECEIPT.json")):
            formula = parts[at + 1]
            brew = os.path.join(os.sep.join(parts[:at]) or os.sep, "bin", "brew")
            brew = brew if os.path.isfile(brew) and os.access(brew, os.X_OK) else A.program_path("brew")
            return dict(found, kind="homebrew", where=os.sep.join(parts[:at + 2]), missing=None if brew else "brew",
                        update=[brew or "brew", "upgrade", formula], remove=[brew or "brew", "uninstall", formula])
    if _hook_contains(prefix, package):
        for kind, marker, tool, verb in (("pipx", "pipx_metadata.json", "pipx", []),
                                         ("uv", "uv-receipt.toml", "uv", ["tool"])):
            if os.path.isfile(os.path.join(prefix, marker)):
                program, name = A.program_path(tool), os.path.basename(prefix)
                return dict(found, kind=kind, where=prefix, missing=None if program else tool,
                            update=[program or tool, *verb, "upgrade", name],
                            remove=[program or tool, *verb, "uninstall", name])
    sites = list(site.getsitepackages()) if hasattr(site, "getsitepackages") else []
    user = site.getusersitepackages() if hasattr(site, "getusersitepackages") else None
    if user and os.path.realpath(user) == source:
        flags = ["--user"]
    elif any(os.path.realpath(path) == source for path in sites):
        flags = []
    else:
        return found
    return dict(found, kind="pip", where=source,
                update=[python, "-m", "pip", "install", "--upgrade", *flags, DISTRIBUTION],
                remove=[python, "-m", "pip", "uninstall", DISTRIBUTION])


def _clone_state(clone):
    """(why `git pull --ff-only` must not run in this clone, or None; its branch and what that tracks).

    Uncommitted changes to what git tracks are a person's work, and an update is no reason to put them at risk.
    Untracked files do not count: a fast-forward touches one only when it brings a file of that name itself, and
    then git refuses before it writes anything. A detached HEAD, or a branch that tracks nothing, has nothing a
    pull can fast-forward to. A git that cannot answer is a refusal too, never a clean clone.
    """
    try:
        status = _hook_git(clone, "status", "--porcelain", "--untracked-files=no")
        branch = _hook_git(clone, "symbolic-ref", "--quiet", "--short", "HEAD")
        upstream = _hook_git(clone, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
    except _HookResolutionError as exc:
        return f"git cannot read the clone at {clone}: {exc}", None
    if status.returncode:
        detail = status.stderr.decode(UTF8, "replace").strip()[:160] or f"git exit {status.returncode}"
        return f"git cannot read the clone at {clone}: {detail}", None
    changed = [line[3:] for line in status.stdout.decode(UTF8, "replace").splitlines() if line.strip()]
    if changed:
        more = f" and {len(changed) - 3} more" if len(changed) > 3 else ""
        return (f"the clone at {clone} has uncommitted changes ({', '.join(changed[:3])}{more}); commit or stash "
                "them, then run polyctl update again"), None
    name = branch.stdout.decode(UTF8, "replace").strip()
    if branch.returncode or not name:
        return f"the clone at {clone} is on no branch (a detached HEAD); check out the branch to update", None
    tracked = upstream.stdout.decode(UTF8, "replace").strip()
    if upstream.returncode or not tracked:
        return (f"branch {name} of the clone at {clone} tracks no upstream; set one with "
                "`git branch --set-upstream-to`"), None
    return None, f"branch {name}, tracking {tracked}"


def _confirm(question):
    """A person's answer at the terminal: True for yes, False for anything else, None when nobody can be asked.

    Nobody can when standard input is no terminal - a pipe, a scheduled job, an agent's tool call - or is a
    terminal nobody can type into, as a chat's `!` command input is (`isatty()` is True and `input()` raises
    `EOFError`, HARNESS-SEEN-EOF): EOF is nobody answering, not a person saying no, and silence must not read as
    consent.
    """
    try:
        if sys.stdin is None or not sys.stdin.isatty():
            return None
        return input(question).strip().lower() in ("y", "yes")
    except (EOFError, OSError, ValueError):
        return None


def _no_answer_why():
    """Why `_confirm` returned `None`: standard input is not a terminal, or ended before an answer came (LOWS-0.7)."""
    try:
        tty = bool(sys.stdin is not None and sys.stdin.isatty())
    except (OSError, ValueError):
        tty = False
    return "standard input ended before an answer came" if tty else "standard input is not a terminal"


def _run_update(argv, env=None):
    """Run one update in the foreground, its output going to the person as the tool writes it.

    The exit status, or None when the program cannot be started. polyctl reads none of what it prints: whether
    anything was newer, and what changed, is the tool's to say.
    """
    try:
        return subprocess.run(argv, env=env).returncode
    except OSError:
        return None


def cmd_update(cfg, args):
    """Update polyctl the way it was installed, having said what will run (UPDATE-UNINSTALL).

    A clone is fast-forwarded, a Homebrew, pipx or uv install is upgraded by its own tool, and a pip install by
    this interpreter's pip. The command is printed before anything runs, and it runs on --yes or a yes at the
    terminal; --dry-run prints it and stops. A clone with uncommitted changes, on no branch or tracking nothing is
    refused first, and so is an installation polyctl cannot tell. Exit 0 once the update ran, or on a dry run; 1 when
    it was refused, declined or failed.
    """
    found = _installation()
    kind = found["kind"]
    print(f"polyctl {__version__}, " + (f"installed {INSTALLED_HOW[kind]} at {found['where']}" if kind
                                   else f"running from {found['where']}"))
    if kind is None:
        print(f"{C['red']}not updated{C['reset']}: this is no git clone, and no Homebrew, pipx, uv or pip "
              "installation holds it; update it the way you installed it")
        return 1
    if found["missing"]:
        print(f"{C['red']}not updated{C['reset']}: {found['missing']} updates this installation, and it is not "
              "on PATH")
        return 1
    if kind == "clone":
        problem, detail = _clone_state(found["where"])
        if problem:
            print(f"{C['red']}not updated{C['reset']}: {problem}")
            return 1
        print(f"  {detail}")
    print(f"will run: {_argv_text(found['update'])}")
    if args.dry_run:
        print(f"{C['dim']}dry run: nothing was run{C['reset']}")
        return 0
    if not args.yes:
        answer = _confirm("run it? [y/N] ")
        if not answer:
            print("not run" + (f": nobody can answer here, {_no_answer_why()}; run it again with --yes"
                               if answer is None else ""))
            return 1
    code = _run_update(found["update"], found["env"])
    if code is None:
        print(f"{C['red']}update failed{C['reset']}: {found['update'][0]} could not be started")
        return 1
    if code:
        print(f"{C['red']}update failed{C['reset']}: {os.path.basename(found['update'][0])} exited {code}; "
              "what it said is above")
        return 1
    print(f"{C['green']}updated{C['reset']}; `polyctl --version` names the version now installed")
    return 0


# ---- polyctl uninstall ---------------------------------------------------------------------------------------------

def _machine_jobs():
    """(kind, name) of every job polyctl scheduled on this machine, as `_unschedule` takes one.

    launchd: every label in polyctl's namespace (LAUNCHD_NAMESPACE, beside `_launchd_label`), whether its plist is in
    LaunchAgents or launchd holds it loaded with the plist gone, so the jobs of a project deleted since, or never
    in the registry, go with the rest. A user systemd (LINUX-SCHEDULER) likewise: every unit in polyctl's namespace,
    `polyctl-<job>-<project>` (`_systemd_unit`), with a file in the user unit directory - the link `enable` made
    counts - and, for each project the registry knows, a job the manager still runs after its files went, as
    `_installed_jobs` reads a job (LEADS-INSTALL). Task Scheduler offers no namespace to list, so there they are
    the tasks of the projects the machine registry knows, named as `polyctl watchdog install` names them. A launchd
    whose listing failed read as holding nothing loaded; its labels are then those of the projects the registry
    knows, each tried and named, as Task Scheduler's are (LEADS-INSTALL).
    """
    if os.name == "nt":
        found = []
        for key in sorted(A.project_registry()):
            found += [job for job in _installed_jobs(key) if job not in found]
        return found
    if _scheduler() == "systemd":
        timers, poller, jobs = tuple(f"polyctl-{job}-" for job in SYSTEMD_JOBS), f"polyctl-{SYSTEMD_POLLER}-", set()
        for directory in (_systemd_dir(), *(os.path.join(_systemd_dir(), f"{target}.target.wants")
                                            for target in ("timers", "default"))):
            try:
                names = os.listdir(directory)
            except OSError:
                continue
            for name in names:
                unit, _, kind = name.rpartition(".")
                if name.startswith(timers) and kind in ("service", "timer"):
                    jobs.add(unit + ".timer")
                elif name.startswith(poller) and kind == "service" and not _poller_of_another(name):
                    jobs.add(name)
        for key in sorted(A.project_registry()):
            jobs |= {name for _, name in _installed_jobs(key)}
        return [(_systemd_kind(name), name) for name in sorted(jobs)]
    try:
        names = os.listdir(os.path.dirname(_launchd_plist(LAUNCHD_NAMESPACE)))
    except OSError:
        names = []
    labels = {name[:-len(".plist")] for name in names
              if name.startswith(LAUNCHD_NAMESPACE) and name.endswith(".plist")}
    listed, status = _launchctl("list")
    labels |= {label for label in (line.rsplit("\t", 1)[-1].strip() for line in listed.split("\n"))
               if label.startswith(LAUNCHD_NAMESPACE)}
    for key in sorted(A.project_registry()) if status != 0 else []:
        labels |= {label for _, label in _installed_jobs(key)}
    return [("launchd job", label) for label in sorted(labels)]


def _serves_polyctl(entry, root):
    """Whether an MCP server entry is the one `polyctl init` registered for the project at `root`: it runs
    `polyctl … -C <root> mcp serve` (UPDATE-UNINSTALL-2).

    skillkit.register_mcp writes {command: the polyctl it found, args: [-C, <root>, mcp, serve]}, followed by
    `--role <role>` when the registration names one (MCP-ROLES); an agent's own CLI, asked to register the
    same, keeps the command, and a polyctl run as `python -m polyctl` keeps its interpreter. So an entry is polyctl's when
    its arguments end with `mcp serve` and nothing after it but polyctl's own options, `--role`,
    `--allow-verify` and the ones that close an access class (FAB-792), whatever its command is called: a server named `polyctl` whose program is another one
    called polyctl was taken for polyctl's on its name alone, and removed. And the `-C` right before `mcp serve` names
    this project, as every registration polyctl wrote does: one that serves another project, or any program whose
    arguments merely end in `mcp serve`, was taken with this project's and removed (LEADS-INSTALL). One polyctl
    registered some other way is left, since leaving it is the smaller harm.
    """
    if not isinstance(entry, dict):
        return False
    args = entry.get("args")
    words = [str(word) for word in args] if isinstance(args, list) else []
    served = [index for index in range(2, len(words) - 1) if words[index:index + 2] == ["mcp", "serve"]]
    if not served or words[served[-1] - 2] not in ("-C", "--root"):
        return False
    named = os.path.join(root, os.path.expanduser(words[served[-1] - 1]))
    if os.path.normcase(os.path.realpath(named)) != os.path.normcase(os.path.realpath(root)):
        return False
    from .mcp import ALLOW_RUN, CLOSING_FLAGS
    rest, index = words[served[-1] + 2:], 0
    while index < len(rest):
        if rest[index] in (ALLOW_RUN, *CLOSING_FLAGS.values()) or rest[index].startswith("--role="):
            index += 1
        elif rest[index] == "--role" and index + 1 < len(rest):
            index += 2
        else:
            return False
    return True


def _mcp_entries(root):
    """([(file, key, remove when empty)] holding polyctl's MCP server entry, [(file, why)] that could not be read).

    Looked for where `polyctl init` merged the entry (skillkit.register_mcp): in the file each adapter declares, under
    the key it declares. Two adapters may declare one file: it may go when either says so. A declared file that
    resolves outside the project is not read, so an adapter a project declares for itself cannot point an
    uninstall at another file. `polyctl remove` takes its project's entries from here too (UPDATE-UNINSTALL-2).
    """
    from . import skillkit
    declared = {}
    for _, adapter in skillkit.setup_adapters(root):
        mcp = adapter.get("mcp") or {}
        if not mcp.get("file"):
            continue
        spot = (os.path.join(root, *str(mcp["file"]).split("/")), mcp.get("key", "mcpServers"))
        declared[spot] = declared.get(spot, False) or bool(mcp.get("remove_when_empty"))
    found, unread = [], []
    for (path, key), remove_when_empty in sorted(declared.items()):
        if not os.path.isfile(path) or not _hook_contains(root, path):
            continue
        try:
            with open(path, encoding=UTF8) as fh:
                document = json.load(fh)
        except (OSError, ValueError) as exc:
            unread.append((path, " ".join(str(exc).split())))
            continue
        servers = document.get(key) if isinstance(document, dict) else None
        if isinstance(servers, dict) and _serves_polyctl(servers.get("polyctl"), root):
            found.append((path, key, remove_when_empty))
    return found, unread


# What an MCP file that changed while polyctl took its entry out is left with, and what the person does.
MCP_CHANGED = "it changed while polyctl was taking its entry out, and is left as it now is; run the removal again"


def _drop_mcp_entry(path, key, remove_when_empty, root):
    """Take polyctl's server out of one MCP file of the project at `root`, every other entry and key kept; "entry" or
    "file", what went.

    Written whole and durably, through the project's own folders and file, never a symbolic link. The file itself goes
    only when its adapter says so and nothing but the empty server table is left in it. Raises OSError or
    ValueError when the file cannot be read or written, no longer holds polyctl's entry, resolves outside the project,
    or changed meanwhile.

    The file is found again here, without following links even to another file inside the project: `_mcp_entries`
    found it before the jobs and hooks went, and a link swapped in since redirected the write (LEADS-INSTALL).
    Storage holds the folders for the read, write and rename: relative descriptors on POSIX, native handles without
    delete sharing
    on Windows, and refusal where neither is available. A file that goes has its directory synced where the
    platform supports it, as a replaced one has (storage.replace_file_durably).

    A change another program made meanwhile was overwritten (LEADS-INSTALL). The new file is written and synced
    first, and the bytes are read again as the last thing before the rename or the delete: a change made until
    then is left as it is, and said. What files cannot close is the instant between that reading and the rename
    or the delete, a few system calls long: a program that replaces the file in it loses its change. No lock
    helps there, since nothing else that writes these files - a harness, an editor, `polyctl init` - takes one.
    """
    real = os.path.realpath(path)
    if not _hook_contains(root, real):
        raise ValueError(f"it resolves to {real}, outside the project, and is not written there; take polyctl's entry "
                         "out of it by hand if it is there")
    from . import storage
    base = os.path.realpath(root)
    # The containment check above is a diagnostic, not the path to open: resolving a link within the project
    # would otherwise rewrite or unlink its target while leaving the link behind (LEADS-INSTALL).
    steps = storage._tree_parts(os.path.relpath(path, root))
    with storage._tree_folder(base, steps[:-1], make=False) as directory:
        if directory is None:
            raise FileNotFoundError(path)
        return _drop_mcp_entry_in(directory, steps[-1], key, remove_when_empty, root)


def _mcp_without_polyctl(data, key, root):
    """The MCP document in `data` with polyctl's server taken out; ValueError when it holds none of this project's."""
    document = json.loads(data.decode(UTF8))
    servers = document.get(key) if isinstance(document, dict) else None
    if not isinstance(servers, dict) or not _serves_polyctl(servers.get("polyctl"), root):
        raise ValueError(f"no `polyctl` entry under {key} any more")
    del servers["polyctl"]
    return document


def _drop_mcp_entry_in(directory, name, key, remove_when_empty, root):
    """`_drop_mcp_entry` on the file `name` in an open directory, every step through it (LEADS-INSTALL)."""
    import secrets
    from . import storage

    def read():
        with os.fdopen(storage._tree_open(directory, name, os.O_RDONLY), "rb") as fh:
            return fh.read(), os.fstat(fh.fileno()).st_mode & 0o7777

    data, mode = read()
    document = _mcp_without_polyctl(data, key, root)
    if remove_when_empty and document == {key: {}}:
        if read()[0] != data:                       # the last thing before the delete (see _drop_mcp_entry)
            raise ValueError(MCP_CHANGED)
        storage._tree_unlink(directory, name)
        storage._tree_sync(directory, os.fsync)
        return "file"
    payload = json.dumps(document, indent=2).encode(UTF8)
    temporary = f".{name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    fd = storage._tree_open(directory, temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        _write_whole(fd, payload, temporary, mode=mode if isinstance(directory, int) else None)
        if read()[0] != data:                       # the last thing before the rename (see _drop_mcp_entry)
            raise ValueError(MCP_CHANGED)
        storage._tree_rename(directory, temporary, name)
    except BaseException:
        try:
            storage._tree_unlink(directory, temporary)
        except OSError:
            pass
        raise
    storage._tree_sync(directory, os.fsync)
    return "entry"


def _write_whole(fd, payload, name, mode=None):
    """Write `payload` whole to the new file open at `fd`, sync it and close it, whatever happens."""
    try:
        if mode is not None:
            os.fchmod(fd, mode)
        view = memoryview(payload)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError(f"writing {name} made no progress")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)


def _registry_problem():
    """Why the machine registry cannot be read, or None; a registry that is simply not there is no problem.

    A.project_registry() reads an unreadable registry as holding no project, which for an uninstall would be a
    silent pass over every project's hooks.
    """
    path = A.project_registry_path()
    try:
        with open(path, encoding=UTF8) as fh:
            rows = json.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        return (f"{_home_relative(path)} cannot be read ({' '.join(str(exc).split())}), so no project's hooks are "
                "looked at")
    return None if isinstance(rows, dict) else (f"{_home_relative(path)} holds no JSON object, so no project's "
                                                "hooks are looked at")


def _uninstall_projects():
    """What an uninstall finds in each project the machine registry knows: one dict per resolved path.

    names, every name the registry holds for the path, and root; gone when the directory is not there; problem
    when its hooks cannot be resolved in a git work tree; inv, the hook inventory `_hooks_uninstall` acts on;
    hooks, the files it would remove; stays, polyctl's hooks it leaves - tracked, of a track state git cannot measure
    (outside every work tree), or not polyctl's exact bytes; mcp and unread, from `_mcp_entries`.
    """
    rows = {}
    for name, row in sorted(A.project_registry().items()):
        if row["root"] in rows:
            rows[row["root"]]["names"].append(name)
            continue
        project = rows[row["root"]] = {"names": [name], "root": row["root"], "gone": False, "problem": None,
                                       "inv": None, "hooks": [], "stays": [], "mcp": [], "unread": []}
        root = row["root"]
        if not os.path.isdir(root):
            project["gone"] = True
            continue
        inv = _polyctl_hook_inventory(root)
        if inv["error"]:
            try:
                in_git = _hook_git(root, "rev-parse", "--git-dir").returncode == 0
            except _HookResolutionError:
                in_git = True                   # unknown: say so rather than call it hook-free
            project["problem"] = f"its hooks cannot be resolved: {inv['error']}" if in_git else None
        else:
            project["inv"] = inv
            project["hooks"] = _hook_removal_plan(inv)
            project["stays"] = [target for target in inv["targets"] if target not in project["hooks"]
                                and _state_base(target["static_state"]) in POLYCTL_HOOK_STATES]
        project["mcp"], project["unread"] = _mcp_entries(root)
    return list(rows.values())


def _program_removal(found):
    """What removes the polyctl program itself, as an instruction to a person: `polyctl uninstall` runs none of it."""
    if found["remove"]:
        return f"run `{_argv_text(found['remove'])}`"
    if found["kind"] == "clone":
        target = os.path.realpath(os.path.join(found["where"], "bin", "polyctl"))
        links = sorted({path for path in (A.program_path("polyctl"), os.path.join(A.HOME, ".local", "bin", "polyctl"))
                        if path and os.path.islink(path) and os.path.realpath(path) == target})
        return f"delete the clone {found['where']}" + "".join(f" and the link {link}" for link in links)
    return "remove it the way it was installed"


def _pinged():
    """How many dead man's switch URLs `polyctl pings setup` recorded: the pings stop with the jobs."""
    try:
        with open(A.pings_path(), encoding=UTF8) as fh:
            urls = json.load(fh)
    except (OSError, ValueError):
        return 0
    return len([url for url in urls.values() if url]) if isinstance(urls, dict) else 0


def _uninstall_leaves(args, found):
    """The lines naming what an uninstall leaves on this machine, and what takes each."""
    lines = ["in each project: .polyctl/ with its ledgers, the mailbox, reviews, the .polyctl-project marker and the "
             "playbook files — `polyctl remove --yes` in a project takes those, while polyctl is still installed",
             f"projects {_home_relative(A.project_registry_path())} does not hold: `polyctl hooks uninstall` in each"]
    if not args.purge:
        lines.append(f"{_home_relative(os.path.join(A.HOME, '.polyctl'))}: polyctl's settings, channel credentials, logs, "
                     "archived reviews and the project registry — `--purge` deletes it")
    lines.append(f"the program itself: {_program_removal(found)}")
    pinged = _pinged()
    if pinged:
        lines.append(f"the dead man's switch: {pinged} ping URL(s) stop being called with the jobs, and the "
                     "service behind them will alarm — pause the check there")
    if _scheduler() == "systemd":
        lines.append("systemd: a unit you wrote to run polyctl stays; polyctl's own, the timers `polyctl watchdog install` wrote "
                     "and the service `polyctl telegram install` wrote, are among the jobs above (LINUX-SCHEDULER)")
    elif A.program_path("systemctl"):
        lines.append("systemd: polyctl schedules no unit of its own here (its jobs are launchd's or Task Scheduler's), "
                     "so a unit you wrote to run polyctl stays")
    return lines


def cmd_uninstall(cfg, args):
    """Take off this machine what polyctl installed on it, a dry run unless --yes (UPDATE-UNINSTALL).

    Three things of polyctl's run or load without anyone asking. Its scheduled jobs go first, each checked gone, so
    none runs against what follows. Then, in every project the machine registry knows, its git hooks - only
    files that are polyctl's exact bytes and untracked, as `polyctl hooks uninstall` takes them, with the same
    --allow-shared-hooks - and the `polyctl` entry `polyctl init` merged into the project's MCP files. The hooks matter
    most: once the program is gone, an enrolled project's hook fails every commit with "polyctl not found". With the
    jobs gone, the watchdog heartbeats of those projects go too, as `polyctl watchdog uninstall` takes one, since a
    heartbeat left behind reads as a dead watchdog.

    What stays is named: each project's own state, ~/.polyctl unless --purge, and the program, with the command
    that removes it. --purge deletes ~/.polyctl only when nothing was left behind, since its registry is how a
    second run finds the projects whose hooks stayed. Exit 1 names each thing left.
    """
    allow = bool(getattr(args, "allow_shared_hooks", False))
    jobs = _machine_jobs()
    unreadable = _registry_problem()
    projects = _uninstall_projects()
    found = _installation()
    home = os.path.join(A.HOME, ".polyctl")
    names = [name for project in projects for name in project["names"]]
    beats = [path for path in (os.path.join(home, A.project_file_name("heartbeat", name)) for name in names)
             if os.path.lexists(path)]

    print(f"{C['b']}polyctl uninstall{C['reset']} {'takes' if args.yes else 'would take'} off this machine:")
    for kind, name in jobs:
        print(f"   {kind} {name}")
    for path in beats:
        print(f"   {_home_relative(path)} (a heartbeat left behind reads as a dead watchdog)")
    if unreadable:
        print(f"   {C['red']}{unreadable}{C['reset']}")
    for project in projects:
        root = project["root"]
        empty = not any(project[what] for what in ("problem", "hooks", "mcp", "stays", "unread"))
        print(f"   {C['b']}{', '.join(project['names'])}{C['reset']}  {root}"
              + (f"  {C['dim']}gone from disk: nothing of it to take{C['reset']}" if project["gone"]
                 else f"  {C['dim']}nothing of polyctl's to take{C['reset']}" if empty else ""))
        if project["problem"]:
            print(f"      {C['red']}{project['problem']}{C['reset']}")
        for target in project["hooks"]:
            needs = target["needs_authorization"] and not allow
            print(f"      hook {target['role']} — {target['path']}"
                  + (f"  {C['yellow']}needs --allow-shared-hooks{C['reset']}" if needs else ""))
        for path, _, _ in project["mcp"]:
            print(f"      the `polyctl` server entry in {os.path.relpath(path, root)} (other entries stay)")
        for target in project["stays"]:
            print(f"      {C['dim']}stays: {target['static_state']} {target['role']} — {target['path']} "
                  f"({target['track_state']}, {target['reachability']}){C['reset']}")
        for path, why in project["unread"]:
            print(f"      {C['red']}cannot read {os.path.relpath(path, root)}{C['reset']}: {why}")
    if args.purge and os.path.lexists(home):
        print(f"   {_home_relative(home)}: every file polyctl keeps on this machine — settings, channel credentials, "
              "logs, archived reviews and the project registry")
    print("it leaves:")
    for line in _uninstall_leaves(args, found):
        print(f"   {C['dim']}{line}{C['reset']}")
    if not args.yes:
        print(f"\nre-run with {C['b']}--yes{C['reset']} to do it")
        return 0

    # The jobs first, in this process, each checked gone: one left behind keeps running against the rest.
    left = []
    for kind, name in jobs:
        problem = _unschedule(name)
        if problem:
            left.append(name)
            print(f"{C['red']}left{C['reset']} {kind} {name}: {problem}")
        else:
            print(f"removed {kind} {name}")
    if left and beats:
        print(f"kept {len(beats)} heartbeat(s): a job left behind still writes one")
    for path in beats if not left else []:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            left.append(path)
            print(f"{C['red']}left{C['reset']} {_home_relative(path)}: {exc}")
    if unreadable:
        left.append(A.project_registry_path())
        print(f"{C['red']}left{C['reset']} the hooks and MCP entries of every project: {unreadable}")
    for project in projects:
        root = project["root"]
        if project["problem"]:
            left.append(root)
            print(f"{C['red']}left{C['reset']} the hooks of {root}: {project['problem']}")
        elif project["inv"] is not None and (project["hooks"] or project["stays"]):
            if _hooks_uninstall(project["inv"], allow):
                left.append(root)
                print(f"{C['red']}left{C['reset']} hooks of {root}, each named above")
        for path, key, remove_when_empty in project["mcp"]:
            shown = os.path.relpath(path, root)
            try:
                gone = _drop_mcp_entry(path, key, remove_when_empty, root)
            except (OSError, ValueError) as exc:
                left.append(path)
                print(f"{C['red']}left{C['reset']} the `polyctl` entry in {path}: {' '.join(str(exc).split())}")
                continue
            print(f"removed {shown} of {root}, which held only polyctl's entry" if gone == "file"
                  else f"removed the `polyctl` entry from {shown} of {root}")
        for path, why in project["unread"]:
            left.append(path)
            print(f"{C['red']}left{C['reset']} {path}: it cannot be read ({why}), so any `polyctl` entry in it stays")
    if args.purge and os.path.lexists(home):
        if left:
            print(f"{C['yellow']}kept{C['reset']} {_home_relative(home)}: {len(left)} thing(s) were left, and its "
                  "registry is how the next `polyctl uninstall` finds them")
        else:
            try:
                shutil.rmtree(home)
                print(f"removed {_home_relative(home)}")
            except OSError as exc:
                left.append(home)
                print(f"{C['red']}left{C['reset']} {_home_relative(home)}: {exc}")
    if left:
        print(f"{C['red']}not complete{C['reset']}: {len(left)} thing(s) left, each named above")
        return 1
    print(f"{C['green']}uninstalled{C['reset']}: polyctl's jobs, hooks and MCP entries are off this machine; "
          f"the program itself stays — {_program_removal(found)}")
    return 0
