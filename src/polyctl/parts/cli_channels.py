"""Channels: MCP and A2A servers, locks, credits, telegram, recall, stats, roles, hunting, content,
rooms, questions, handoff.

A part of src/polyctl/cli.py (#44): moved out byte for byte and run in its namespace by `_part`,
where it stood; it is not importable on its own.
"""


def _serve(module, cfg, extra):
    """Run a server module in this process.

    Calling it beats exec'ing a sibling script: the script path only exists in a
    git clone, and after `pip install polyctl` there is no scripts/ directory to point
    at. Importing works from both.
    """
    sys.argv = ["polyctl-" + module, "-C", cfg["root"]] + extra
    # Each by an import that names it: the move proof reads a module imported by a string as one that may be any (#111).
    if module == "mcp":
        from . import mcp as server
    elif module == "a2a_mcp":
        from . import a2a_mcp as server
    elif module == "a2a":
        from . import a2a as server
    elif module == "telegram":
        from . import telegram as server
    else:
        raise ValueError(f"no server module {module}")
    return server.main()


# A client starts the program a config names, by that name, wherever it runs: one this polyctl cannot name by an absolute
# path is put on PATH first (WINDOWS-NO-CWD-EXEC).
NO_POLYCTL_PROGRAM = ("no polyctl program to name in the config: none is on PATH, and this polyctl was not started from one - put polyctl "
                 "on PATH (pip install polyctl, or link a clone's bin/polyctl) and ask again")


def cmd_mcp(cfg, args):
    """Serve this project's state to any MCP client, over stdio."""
    cfg = _coordination_cfg(cfg, args)
    # The role, project scope and access classes are the server's own arguments, so the config printed for a client carries
    # them too (MCP-ROLES, MCP-RES, FAB-792).
    role = ["--role", args.role] if args.role is not None else []
    project = ["--project", args.project] if getattr(args, "project", None) is not None else []
    access = ((["--no-read"] if getattr(args, "no_read", False) else [])
              + (["--no-write"] if getattr(args, "no_write", False) else [])
              + (["--allow-verify"] if args.allow_verify else []))
    if args.action != "serve":
        command = A.polyctl_program()                   # never one the current directory holds (WINDOWS-NO-CWD-EXEC)
        if command is None:
            print(NO_POLYCTL_PROGRAM); return 1
        print(f"{C['b']}Add to an MCP client's config:{C['reset']}")
        print(json.dumps({"mcpServers": {"polyctl": {
            "command": command, "args": ["-C", cfg["root"], "mcp", "serve"] + project + role + access}}}, indent=2))
        return 0
    return _serve("mcp", cfg, project + role + access)


def cmd_a2a_mcp(cfg, args):
    """Expose configured A2A agents to an MCP client."""
    if args.action != "serve":
        reg = os.path.join(cfg["root"], ".polyctl", "a2a-agents.json")
        command = A.polyctl_program()                   # never one the current directory holds (WINDOWS-NO-CWD-EXEC)
        if command is None:
            print(NO_POLYCTL_PROGRAM); return 1
        print(f"{C['b']}Add to an MCP client's config:{C['reset']}")
        print(json.dumps({"mcpServers": {"a2a": {
            "command": command, "args": ["-C", cfg["root"], "a2a-mcp", "serve"]}}}, indent=2))
        print(f"\n{C['b']}Then register agents in {reg}:{C['reset']}")
        # The example wrote a token into the project's file, which a commit takes: a header names the variable that
        # holds it, and one written out there is refused (LEADS-SECRETS).
        print(json.dumps({"weather": {"url": "https://agent.example.com/a2a/v1",
                                      "headers": {"Authorization": "Bearer ${WEATHER_A2A_TOKEN}"}}}, indent=2))
        print(f"{C['dim']}A credential stays out of the file: ${{NAME}} is read from the environment the client starts "
              f"the bridge with.\nThe dialect is read from each agent's card; set "
              f'"version": "0.3" to pin one.{C["reset"]}')
        return 0
    return _serve("a2a_mcp", cfg, [])


def cmd_a2a(cfg, args):
    """Serve this project's board as A2A tasks, on loopback."""
    if args.action != "serve":
        print(f"{C['b']}polyctl a2a serve --port {args.port}{C['reset']}")
        print(f"  card   http://127.0.0.1:{args.port}/.well-known/agent-card.json")
        print(f"  tasks  http://127.0.0.1:{args.port}/tasks")
        return 0
    return _serve("a2a", cfg, ["--port", str(args.port)])


def _urgent_banner(cfg):
    """Print anything urgent before the caller does something expensive.

    This is the injection point MCP cannot provide. The agent came here on its
    own, on the way to a heavy operation, and that is the last cheap moment to
    tell it the ground moved.
    """
    msgs = A.urgent_messages(cfg["root"], cfg)
    if not msgs:
        return msgs
    print(f"{C['red']}{C['b']}{'━' * 62}{C['reset']}")
    print(f"{C['red']}{C['b']}  {len(msgs)} URGENT message(s) from the architect, unacknowledged"
          f"{C['reset']}")
    for m in msgs:
        print(f"{C['red']}  ·{C['reset']} {C['b']}{A.shown_text(m['title'])}{C['reset']}")
        print(f"    {C['dim']}{A.shown_text(m['id'])}{C['reset']}")
    print(f"{C['dim']}  Read them (polyctl_inbox, or the file) and acknowledge before "
          f"continuing.{C['reset']}")
    print(f"{C['red']}{C['b']}{'━' * 62}{C['reset']}\n")
    # Flush before returning. The caller is about to hand the terminal to a
    # subprocess writing straight to the fd, and buffered output would surface
    # *after* the thing it was warning about — a warning nobody can act on.
    sys.stdout.flush()
    return msgs


def cmd_lock(cfg, args):
    """Run a heavy command under the machine-wide lock.

    `polyctl verify` already serialises its own runs, but the implementer does not go
    through `polyctl verify` — it runs `npm test` directly, as it should. So the lock
    covered the architect's measurements and not the thing they were competing
    with, which is the collision that actually happens.

    Wrapping is the fix, and it generalises past tests: a container build, a
    database restore, an integration environment. Anything that saturates a
    shared machine belongs behind one lock, or the machine is not shared, it is
    contended.

        polyctl lock -- npm test
        polyctl lock --wait 1800 -- docker build .
    """
    if not args.command:
        print(f"usage: {C['b']}polyctl lock -- <command>{C['reset']}")
        holder = A.gate_lock_holder()
        print(f"  {C['dim']}holder:{C['reset']} " +
              (f"{os.path.basename(holder['root'])} ({holder['minutes']}m)"
               if holder else f"{C['dim']}free{C['reset']}"))
        return 0
    import subprocess
    _urgent_banner(cfg)
    if args.command and args.command[0] == "--":
        args.command = args.command[1:]
    if not args.command:
        print("nothing to run")
        return 0
    root = cfg["root"]
    command = list(args.command)
    if not os.path.dirname(command[0]):
        # Named without a directory, the program is the one PATH holds, never one the current directory holds,
        # which Windows looks in first (WINDOWS-NO-CWD-EXEC); one named by its path is that file, as before.
        program = A.program_path(command[0])
        if program is None:
            print(f"{C['red']}{command[0]} is not on PATH{C['reset']}: name it by its path to run it")
            return 127
        command[0] = program
    holder = A.gate_lock_holder()
    if holder and holder.get("root") != root:
        print(f"{C['yellow']}{os.path.basename(holder['root'])} holds the machine lock"
              f"{C['reset']} {C['dim']}({holder['minutes']}m){C['reset']} — waiting up to "
              f"{args.wait}s", flush=True)
    if not A.acquire_gate_lock(root, args.wait):
        print(f"{C['red']}machine still busy after {args.wait}s; not starting{C['reset']}")
        return 2
    try:
        if not _machine_has_room(cfg, args.wait, "the command"):     # memory, paging and disk (MACHINE-PRESSURE)
            return 2
        return subprocess.run(command, cwd=root).returncode
    finally:
        A.release_gate_lock()


def _credits_account_line(api, acct):
    """One adapter's account reading, in a line: its plan, what it used and its reset (CREDITS-ALL).

    A response that omits usage or the limit is no balance: coercing a missing field to zero prints
    `0.00 of 0 (0.0%)` for a figure polyctl never read (CREDITS-ALL).
    """
    from datetime import datetime
    if acct is None:
        return f"{C['dim']}the account: no token available{C['reset']}"
    if acct.get("expired"):
        login = " ".join(api.get("login") or []) or "the CLI's login"
        return f"{C['yellow']}the account: the CLI's token has expired; run {login}{C['reset']}"
    if acct.get("error"):
        return f"{C['yellow']}the account: lookup failed — {acct['error']}{C['reset']}"
    used, limit = acct.get("used"), acct.get("limit")
    has_used = (isinstance(used, (int, float)) and not isinstance(used, bool)
                and used == used and 0 <= used < float("inf"))
    has_limit = (isinstance(limit, (int, float)) and not isinstance(limit, bool)
                 and limit == limit and 0 < limit < float("inf"))
    missing = [name for name, ok in (("usage", has_used), ("limit", has_limit)) if not ok]
    if missing:
        return f"{C['yellow']}the account: reading unavailable — no {' or '.join(missing)} in response{C['reset']}"
    reset = "no reset date in response"
    reset_at = acct.get("reset_at")
    if isinstance(reset_at, (int, float)) and not isinstance(reset_at, bool) and 0 < reset_at < float("inf"):
        try:
            reset = f"resets {C['b']}{datetime.fromtimestamp(reset_at).strftime('%d %b')}{C['reset']}"
        except (OSError, OverflowError, ValueError):
            pass
    return (f"{C['b']}{acct.get('plan') or 'account'}{C['reset']} · {used:,.2f} of {limit:,.0f} "
            f"({used / limit * 100:.1f}%) · {reset}")


def _credits_all(cfg, args):
    """Every shipped adapter's account and local estimate, one block each (CREDITS-ALL).

    A lookup is asked only where the adapter declares one polyctl has a driver for, one request each;
    an adapter that declares none is named with the rest, never shown another harness's figure or
    a zero. The local estimate is read where the adapter declares its transcripts, and `--offline`
    asks nothing. The adapters are the package's: a lookup runs the command its adapter names, and
    a layer an agent can write must not name that command.
    """
    from datetime import date, timedelta
    today = date.today()
    first = today.replace(day=1).isoformat()
    last = ((today.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)).isoformat()
    readable, silent = [], []
    for ident, adapter in sorted(A.package_adapters().items()):
        api = A.usage_api(ident)
        fallback = (adapter.get("billing") or {}).get("fallback") or {}
        if api or fallback.get("transcripts"):
            readable.append((ident, api, fallback))
        else:
            silent.append(ident)
    print(f"{C['b']}polyctl credits --all{C['reset']} {C['dim']}— every account polyctl can read, and this machine's "
          f"estimate{C['reset']}")
    for ident, api, fallback in readable:
        print(f"\n{C['b']}{ident}{C['reset']}")
        if not api:
            print(f"   {C['dim']}the account: {_no_account(ident)}{C['reset']}")
        elif args.offline:
            print(f"   {C['dim']}the account: not asked (--offline){C['reset']}")
        else:
            print("   " + _credits_account_line(api, A.account_usage(adapter_id=ident)))
        if not fallback.get("transcripts"):
            print(f"   {C['dim']}this machine: no transcript estimate declared{C['reset']}")
            continue
        u = A.credit_usage(adapter_id=ident)
        # Only records inside the current calendar month, bounded on both ends: a record dated after
        # the month is named with the earlier ones as left out, never added into this month (CREDITS-ALL).
        here = [v for d, v in u["days"].items() if first <= d <= last]
        outside = sorted(d for d in u["days"] if not (first <= d <= last))
        named = ", ".join(outside) if len(outside) <= 5 else f"{outside[0]}..{outside[-1]}"
        left = f"; {len(outside)} day(s) outside {first[:7]} left out ({named})" if outside else ""
        if here:
            print(f"   {C['dim']}this machine, {first[:7]}: {sum(here):,.2f} on {len(here)} day(s){left}{C['reset']}")
        else:
            print(f"   {C['dim']}this machine: no usage records this month{left}{C['reset']}")
    if silent:
        print(f"\n{C['dim']}no account polyctl can read, and no local estimate declared: {', '.join(silent)}"
              f"{C['reset']}")
    return 0


def cmd_credits(cfg, args):
    """Credit usage: the provider's own figure, with a local estimate behind it.

    Prefer the account. `GetUsageLimits` returns exactly what the dashboard shows,
    authenticated with the token the CLI already holds, so there is no reason to
    estimate when the real number is one request away. The transcript reading
    stays as the offline path and is labelled as the floor it is, because it
    cannot see what ran on another machine. The two thirds of the true figure it
    was once measured at came from reading usage records as running totals, a
    reading that comes to 79% of what this machine's records add up to; the sum
    they are read as now has not been measured against the account.

    The account and the estimate are the implementer's own: the ones its adapter declares
    (ACCOUNT-READERS). The first shipped adapter's were read whatever the implementer ran,
    so an implementer on a harness that bills no account polyctl can read was shown one it never
    spends. It is told it has none, and shown no other harness's figure. With `--all`,
    every shipped adapter that declares a lookup or its transcripts is read, one block each,
    and the rest are named: what another harness bills is readable only where it says so.
    """
    if getattr(args, "all", False):
        return _credits_all(cfg, args)
    from datetime import date, datetime

    ident = A.implementer_adapter_id(cfg)
    api = A.usage_api(ident)
    acct = None if args.offline or not api else A.account_usage(adapter_id=ident)
    if acct and not acct.get("error") and not acct.get("expired"):
        used, limit = acct["used"], acct["limit"]
        pct = used / limit * 100 if limit else 0
        col = C["red"] if pct > 90 else C["yellow"] if pct > 70 else C["green"]
        filled = int(pct / 5)
        reset = datetime.fromtimestamp(acct["reset_at"]).strftime("%d %b") if acct.get("reset_at") else "?"
        print(f"{C['b']}{acct.get('plan') or 'account'}{C['reset']}"
              f"{C['dim']}  resets {reset}{C['reset']}")
        print(f"\n   {col}{'█' * filled}{'░' * (20 - filled)}{C['reset']} {pct:5.1f}%"
              f"   {C['b']}{used:,.2f}{C['reset']} of {limit:,.0f}")
        print(f"   {C['b']}{limit - used:,.2f}{C['reset']} remaining")
        # Whose spend this is: the whole account's, with polyctl's transcript share beside it (#95).
        for line in _account_beside_share(cfg, acct=acct)[1:]:
            print(f"   {line}")
        if acct.get("overage_status") == "DISABLED":
            print(f"\n   {C['dim']}overage disabled — work stops at the limit, it does not "
                  f"bill on{C['reset']}")
        elif acct.get("overage_cap"):
            print(f"\n   {C['dim']}overage {acct['overage_now']:,.2f} of "
                  f"{acct['overage_cap']:,.0f} at {acct.get('overage_rate')}/credit{C['reset']}")

        if args.local:
            u = A.credit_usage(adapter_id=ident)
            month = date.today().replace(day=1).isoformat()
            here = sum(v for d, v in u["days"].items() if d >= month)
            print(f"\n   {C['dim']}local transcript estimate, calendar month {month[:7]}: "
                  f"{here:,.0f}{C['reset']}")
        return 0

    if not api:
        print(f"{C['dim']}the account: {_no_account(ident)}{C['reset']}")
    elif acct and acct.get("expired"):
        login = " ".join(api.get("login") or []) or "the CLI's login"
        print(f"{C['yellow']}The CLI's token has expired.{C['reset']} "
              f"Run {C['b']}{login}{C['reset']} and try again.")
    elif acct and acct.get("error"):
        print(f"{C['yellow']}Account lookup failed:{C['reset']} {acct['error']}")
    elif not args.offline:
        print(f"{C['dim']}No account token available; falling back to transcripts.{C['reset']}")

    u = A.credit_usage(adapter_id=ident)
    if not u["days"]:
        if not api:
            return 0                # nothing to read, and the line above says so
        print(f"{C['dim']}No local sessions with usage records either.{C['reset']}")
        return 1
    impl = cfg.get("implementer") or {}
    adapter = A.load_adapter(impl.get("adapter", "")) if impl else {}
    reset = args.reset_day or (adapter.get("billing") or {}).get("reset_day") or 1
    reset = max(1, min(28, int(reset)))
    periods = {}
    for d, v in u["days"].items():
        y, m, dd = (int(x) for x in d.split("-"))
        if dd < reset:
            m -= 1
            if m == 0:
                y, m = y - 1, 12
        periods[f"{y:04d}-{m:02d}"] = periods.get(f"{y:04d}-{m:02d}", 0) + v
    print(f"\n{C['b']}{C['mag']}── ESTIMATE FROM LOCAL TRANSCRIPTS {'─' * 22}{C['reset']}")
    for pm in sorted(periods):
        print(f"   {pm}   {periods[pm]:>9,.2f}")
    print(f"\n{C['dim']}A floor: only sessions stored here are visible, and the account's"
          f"\nown figure is the one to trust.{C['reset']}")
    return 0


# What keeps the phone channel's poller running where polyctl schedules none, as `polyctl telegram install`, `uninstall`
# and `status` say when they refuse: only macOS has launchd (LEADS-SECRETS), and on Linux it is a systemd user service
# (FAB-791).
TELEGRAM_POLLER_ELSEWHERE = {
    "schtasks": "Windows does not have; schedule `polyctl telegram poll` with Task Scheduler instead",
}
TELEGRAM_LINGER_ADVICE = ("the poller runs while you are logged in; to keep it running after you log out: "
                          "loginctl enable-linger")


def _telegram_steps(conf):
    """The steps of `polyctl telegram setup`, in the machine's language: the phone channel is the machine's
    (LANGUAGE-OUTPUT)."""
    print(f"{C['b']}1.{C['reset']} Telegram: {C['b']}@BotFather{C['reset']} → /newbot → token")
    print(f"{C['b']}2.{C['reset']} {language.text(None, 'telegram.setup-chat')}")
    # How the file is kept private is the platform's: Windows keeps no file mode (WINDOWS-SAY-WHY).
    kept = language.text(None, "private-file.kept-windows" if os.name == "nt" else "private-file.kept")
    print(f"{C['b']}3.{C['reset']} " + language.text(None, "telegram.setup-file", b=C["b"], reset=C["reset"],
                                                      conf=conf, kept=kept))
    if os.name == "nt":
        print(f"   {C['dim']}{language.text(None, 'private-file.windows')}{C['reset']}")
    # The poller is a launchd job, or a systemd service: where there is neither it is started by hand (LEADS-SECRETS).
    then = "install" if _scheduler() in ("launchd", "systemd") else "poll"
    print(f"\n{C['b']}4.{C['reset']} {C['b']}polyctl telegram test{C['reset']} → {C['b']}polyctl telegram {then}{C['reset']}")
    print(f"\n{C['dim']}The allowlist is not optional: an inbound channel without one")
    print(f"is an authority surface open to whoever finds the bot.{C['reset']}")


def _telegram_setup(args):
    """`polyctl telegram setup`: its steps, then the bot token asked at the terminal and not shown, and the file polyctl writes.

    The steps had a person put the token into a curl command line - on Windows a PowerShell one - to find their
    chat id, then echo the file into ~/.polyctl and chmod it: the shell's history and the process list kept the token,
    and anyone on the machine could read the file until the chmod. polyctl asks for the token now, as `polyctl email setup`
    asks for an account's password (EMAIL-SETUP-PROMPT), finds the chats that wrote to the bot with it, and writes
    the file itself, 0600 from its creation (LEADS-SECRETS).
    """
    from . import telegram
    token_env = getattr(args, "token_env", None)
    chats = list(dict.fromkeys(getattr(args, "chat", None) or []))
    at_terminal = sys.stdin.isatty()
    if not token_env and not chats:
        _telegram_steps(telegram.CONF)
        if not at_terminal:
            print("\n" + language.text(None, "telegram.setup-no-terminal"))
            return 0
        print()
    if token_env:
        # Read once from the environment, for a script: a token on a command line stays in the shell's history.
        token = os.environ.get(token_env)
        if not token:
            print(f"{C['red']}not saved{C['reset']}: ${token_env} is {'empty' if token == '' else 'not set'}")
            return 2
    elif not at_terminal:
        print(f"{C['red']}not saved{C['reset']}: the bot token is asked at a terminal, and none is attached; "
              "--token-env names a variable that holds it")
        return 2
    else:
        token = _hidden_input("bot token (not shown): ")
        if token is None:
            print(f"{C['red']}not saved{C['reset']}: this terminal cannot hide what is typed, and a token typed here "
                  "would stand in its scrollback; --token-env names a variable that holds it")
            return 2
    token = token.strip()
    if not token:
        print(f"{C['red']}not saved{C['reset']}: no token was given"); return 2
    if not telegram.TOKEN_SHAPE.fullmatch(token):
        print(f"{C['red']}not saved{C['reset']}: that is no bot token; @BotFather gives one as the bot's number, a "
              "colon, then letters and digits")
        return 2
    if not chats:
        found, why = telegram.recent_chats(token)
        if found is None:
            print(f"{C['red']}not saved{C['reset']}: Telegram did not say which chats wrote to the bot ({why}); "
                  "check the token with @BotFather, or name the chats it allows with --chat")
            return 2
        if found:
            print("chats that wrote to the bot:")
            for chat, name in found.items():
                print(f"   {chat:>14}  {name}")
        else:
            print(f"{C['yellow']}no chat wrote to the bot in the last 24 hours{C['reset']}: write it a message, "
                  "then run this again, or name a chat whose id you know")
        if not at_terminal:
            print(f"{C['red']}not saved{C['reset']}: name the chats it allows with --chat"); return 2
        typed = input("chats it allows, their ids separated by spaces: ")
        chats = list(dict.fromkeys(typed.replace(",", " ").split()))
    wrong = [chat for chat in chats if not telegram.CHAT_SHAPE.fullmatch(chat)]
    if wrong:
        print(f"{C['red']}not saved{C['reset']}: a chat id is a number, as Telegram gives it: {', '.join(wrong)}")
        return 2
    if not chats:
        print(f"{C['red']}not saved{C['reset']}: no chat was allowed, and the allowlist is not optional")
        return 2
    telegram.save(token, chats)
    print(f"{C['green']}saved{C['reset']} {telegram.CONF} ({_private_mode()}): {len(chats)} chat(s) allowed")
    print(f"now: {C['b']}polyctl telegram test{C['reset']}")
    return 0


def _hidden_input(prompt):
    """What a person types at `prompt` with nothing shown, or None where this terminal cannot hide it.

    getpass falls back to reading the line as typed, echo on, where it cannot turn a terminal's echo off - a terminal
    emulator that refuses it, a pipe that passes for a terminal - and says so only in a warning: a token or a password
    typed there stood in the terminal's scrollback and in whatever recorded the session (LEADS-SECRETS). Its warning is
    taken as the refusal it is, before anything is read.
    """
    import getpass
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(prompt)
        except getpass.GetPassWarning:
            return None


def _telegram_systemd_install(cfg, unit):
    """Write the phone channel's poller as a systemd user service, enable it and start it; 0 once it runs (FAB-791).

    It is the launchd job in systemd's words: `polyctl telegram poll`, started again whenever it ends, by an absolute
    program and with the PATH the watchdog's jobs get. Its text holds no token, which the poller reads from
    ~/.polyctl/telegram.json. Run again, it writes the same unit and restarts the poller. Where no user systemd answers
    nothing is written, and an install that does not end with the poller running takes off all of what it wrote.
    """
    import shlex
    from .storage import ReplacedNotDurable, replace_file_durably
    # The program is one a scheduler can start, as the watchdog's jobs name theirs (SAFE-REMOVE-2).
    argv = _scheduled_argv("polyctl", ("bin", "polyctl"), "polyctl")
    if argv is None:
        return _schedule_refused(["polyctl"])
    root, service = cfg["root"], unit + ".service"
    argv = argv + ["-C", root, "telegram", "poll"]
    refused = f"{C['red']}not installed{C['reset']}: "
    if _poller_of_another(service):
        print(f"{refused}{_home_relative(os.path.join(_systemd_dir(), service))} is a unit polyctl did not write")
        print("  nothing was changed. If it runs the poller, it does what this install would; to have polyctl's in its "
              f"place, disable it (systemctl --user disable --now {service}), move the file away and install again")
        return 1
    problem = _systemd_user_problem()
    if problem:
        print(f"{refused}no user systemd — {problem}")
        print("  nothing was written. Any service manager this machine has can keep the poller running: "
              + shlex.join(argv))
        return 1
    log = _job_log("telegram-log", A.project_key(root).lower())
    # StandardOutput=append: takes a path as it stands, with no escape a line break could be written as.
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in log):
        print(f"{refused}a unit cannot send output to a path holding a control character: {log!r}")
        return 1
    text = SYSTEMD_POLLER_SERVICE.format(
        description=_systemd_text(f"polyctl telegram poller for {root}"), argv=_systemd_command(argv),
        path=_systemd_word(f"PATH={_scheduled_path()}", expand=False), log=log.replace("%", "%%"))
    try:
        os.makedirs(os.path.dirname(log), exist_ok=True)
        replace_file_durably(os.path.join(_systemd_dir(), service), text.encode(UTF8, "surrogateescape"))
    except ReplacedNotDurable:
        pass                                    # the unit is in its place, which is all systemd reads
    except OSError as exc:
        print(f"{refused}cannot write {_home_relative(os.path.join(_systemd_dir(), service))}: {exc}")
        return 1
    # Restarted rather than started: on a reinstall the running poller takes up what the unit says now.
    failed = None
    for step in (("daemon-reload",), ("enable", service), ("restart", service)):
        said, status = _systemctl(*step, merge=True)
        if status != 0:
            failed = said.split("\n")[0].strip() or f"systemctl --user {step[0]} " + (
                "could not be run" if status is None else f"exited {status}")
            break
    if failed is None:
        state = _systemd_states(service)[service]
        if state != "active":
            failed = f"{service} is {state or 'not known to the user manager'} after its start"
    if failed:
        print(f"{refused}{failed[:240]}")
        left = _systemd_unschedule(service)
        print(f"  {C['red']}left{C['reset']} {service}: {left}" if left else
              f"  {service} was taken off again; what the poller printed, if it ran: {log}")
        return 1
    print(f"{C['green']}installed{C['reset']} {service}")
    print(f"  unit: {_home_relative(os.path.join(_systemd_dir(), service))}")
    print(f"  log: {log}")
    print(f"  remove with: polyctl -C {root} telegram uninstall")
    if _systemd_linger() == "no":
        print(f"  {C['yellow']}{TELEGRAM_LINGER_ADVICE}{C['reset']}")
    return 0


def _telegram_systemd_uninstall(unit):
    """Take the poller's service off the user systemd, checked gone; 1 when some of it is left, named."""
    service = unit + ".service"
    if _poller_of_another(service):
        print(f"{service} is a unit polyctl did not write: it was left as it is, and nothing of polyctl's is installed")
        return 0
    there = _systemd_there(service)
    left = _systemd_unschedule(service) if there else None
    if left:
        print(f"{C['red']}left{C['reset']} {service}: {left}")
        return 1
    print(f"removed {service}" if there else f"{service} is not installed: nothing to remove")
    return 0


def _telegram_systemd_status(unit):
    """What `polyctl telegram status` says of the poller's service: running, installed but not running, not installed, or
    that no user systemd answers here, and why."""
    service = unit + ".service"
    written = os.path.lexists(_systemd_job(service)[1][0])
    if _poller_of_another(service):
        return (f"{C['yellow']}not polyctl's{C['reset']} — {service} is a unit polyctl did not write; "
                f"systemctl --user status {service} says how it is")
    problem = _systemd_user_problem()
    if problem:
        return (f"{C['yellow']}no user systemd{C['reset']} — {problem}; the poller's unit file is "
                + ("there" if written else "not there"))
    states = _systemd_states(service)
    state, running = states[service], _systemd_running(states)
    if state in ("active", "reloading"):
        lingers = f" — {TELEGRAM_LINGER_ADVICE}" if written and _systemd_linger() == "no" else ""
        return f"{C['green']}running{C['reset']}{lingers}" if written else (
            f"{C['yellow']}running without its unit file{C['reset']} — polyctl telegram uninstall stops it")
    if running is True:
        return (f"{C['yellow']}not running now{C['reset']} — systemd says {state}: it is being stopped, or started again "
                f"after it ended; systemctl --user status {service}")
    if running is not False:
        return f"{C['yellow']}unknown{C['reset']} — {running}"
    if written:
        return (f"{C['yellow']}installed, not running{C['reset']} — systemd says {state}; polyctl telegram install "
                "starts it again")
    return f"{C['dim']}not installed — polyctl telegram install{C['reset']}"


def cmd_telegram(cfg, args):
    """Set up, test, or run the phone channel.

    The inbound direction is the reason this exists. When the architect's quota
    runs out everything stops — twice in one day here — and a person who can write
    a decision from a phone at that moment keeps it moving. Their message becomes
    an urgent file in the mailbox, which is what the architect's own decisions
    already are.
    """
    from . import telegram
    conf = telegram.CONF
    c = telegram.config()
    label = _launchd_label("telegram", A.project_key(cfg["root"]))

    if args.action == "setup":
        return _telegram_setup(args)

    if args.action == "test":
        if not c:
            print(f"{C['red']}No config at {conf}{C['reset']} — run {C['b']}polyctl telegram setup{C['reset']}")
            return 1
        name = cfg.get("project") or os.path.basename(cfg["root"])
        n = telegram.send(language.text(cfg, "telegram.test", name=name), cfg["root"])
        print(f"{C['green']}sent to {n} chat(s){C['reset']}" if n else
              f"{C['red']}send failed{C['reset']} — check the token and the chat ids")
        return 0 if n else 1

    if args.action == "poll":
        return _serve("telegram", cfg, ["--once"] if args.once else [])

    scheduler = _scheduler()
    unit = _systemd_unit(SYSTEMD_POLLER, A.project_key(cfg["root"])) if scheduler == "systemd" else None
    if scheduler not in ("launchd", "systemd") and args.action in ("install", "uninstall", "status"):
        # The poller is a launchd job, or a systemd service on Linux (FAB-791). On Windows, which has neither, these
        # printed success and did nothing (#71).
        print(f"{C['yellow']}refused{C['reset']}: the telegram poller is scheduled with launchd, which "
              + TELEGRAM_POLLER_ELSEWHERE.get(scheduler, f"{sys.platform} does not have; keep `polyctl telegram poll` "
                                                         "running with its own service manager instead"))
        return 1

    if args.action == "uninstall":
        if unit:
            return _telegram_systemd_uninstall(unit)
        _launchctl("bootout", _launchd_domain(label))
        p = os.path.join(A.HOME, "Library", "LaunchAgents", label + ".plist")
        if os.path.exists(p):
            os.remove(p)
        print(f"removed {label}")
        return 0

    if args.action == "install":
        if not c:
            print(f"{C['red']}No config{C['reset']} — run polyctl telegram setup first")
            return 1
        if unit:
            return _telegram_systemd_install(cfg, unit)
        # The program is one a scheduler can start, as the watchdog's jobs name theirs: never this process's
        # argv[0], which under `python -m polyctl` is a module file launchd cannot run (SAFE-REMOVE-2).
        argv = _scheduled_argv("polyctl", ("bin", "polyctl"), "polyctl")
        if argv is None:
            return _schedule_refused(["polyctl"])
        log = os.path.join(A.HOME, ".polyctl", A.project_file_name("telegram-log", A.project_key(cfg["root"]).lower()))
        # KeepAlive rather than StartInterval: long polling holds the connection
        # open, so the job wants restarting when it ends, not running on a clock.
        plist = os.path.join(A.HOME, "Library", "LaunchAgents", label + ".plist")
        open(plist, "w", encoding=UTF8).write(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0"><dict>\n'
            f'  <key>Label</key><string>{label}</string>\n'
            '  <key>ProgramArguments</key>\n'
            f'  <array>{"".join(f"<string>{word}</string>" for word in argv)}<string>-C</string>'
            f'<string>{cfg["root"]}</string>\n'
            '    <string>telegram</string><string>poll</string></array>\n'
            f'  <key>EnvironmentVariables</key><dict><key>PATH</key><string>{_launchd_path()}</string></dict>\n'
            '  <key>KeepAlive</key><true/>\n  <key>RunAtLoad</key><true/>\n'
            f'  <key>StandardOutPath</key><string>{log}</string>\n'
            f'  <key>StandardErrorPath</key><string>{log}</string>\n'
            '</dict></plist>\n')
        _launchctl("bootout", _launchd_domain(label))
        _launchctl("bootstrap", _launchd_domain(), plist, merge=True)
        print(f"{C['green']}installed{C['reset']} {label}")
        return 0

    print("config          " + (f"{C['green']}{conf}{C['reset']}" if c else
                                f"{C['red']}missing{C['reset']} — polyctl telegram setup"))
    if c:
        print(f"chats allowed   {len(c['chats'])}")
    if unit:
        print("poller          " + _telegram_systemd_status(unit))
        return 0
    print("poller          " + (f"{C['green']}running{C['reset']}"
                                if _launchd_listed(label) else
                                f"{C['dim']}not installed — polyctl telegram install{C['reset']}"))
    return 0


def cmd_ntfy(cfg, args):
    """Outbound phone channel via ntfy (ntfy.sh or a self-hosted ntfy server)."""
    from . import ntfy
    if args.action == "setup":
        if getattr(args, "token", None) is not None:
            print(f"{C['red']}not saved{C['reset']}: an access token on a command line stays in the shell's history "
                  "and the process list; name the variable that holds it with --token-env NAME")
            return 2
        topic_url = getattr(args, "topic_url", None)
        token_env = getattr(args, "token_env", None)
        if not topic_url:
            if token_env:
                print(f"{C['red']}not saved{C['reset']}: setup needs --topic-url URL")
                return 2
            print(language.text(None, "ntfy.setup", conf=ntfy.CONF,
                                kept=language.text(None, "private-file.kept-windows" if os.name == "nt"
                                                   else "private-file.kept")))
            return 0
        token = None
        if token_env:
            # Read once from the environment: an access token is never passed on a command line or printed.
            raw = os.environ.get(token_env)
            if not raw or not raw.strip():
                print(f"{C['red']}not saved{C['reset']}: ${token_env} is "
                      f"{'empty' if raw is not None else 'not set'}")
                return 2
            token = raw.strip()
        try:
            c = ntfy.save(topic_url, token=token)
        except ValueError as exc:
            print(f"{C['red']}not saved{C['reset']}: {exc}")
            return 2
        print(f"{C['green']}saved{C['reset']} {ntfy.CONF} ({_private_mode()}) host={ntfy.host(c)}"
              + (" (token set)" if c.get("token") else ""))
        print(f"now: {C['b']}polyctl ntfy test{C['reset']}")
        return 0
    c = ntfy.config()
    if args.action == "test":
        if not c:
            print(f"{C['red']}not configured{C['reset']} — polyctl ntfy setup")
            return 1
        name = cfg.get("project") or os.path.basename(cfg["root"])
        ok = ntfy.send(language.text(cfg, "ntfy.test", name=name), cfg["root"])
        print(f"{C['green']}sent{C['reset']}" if ok else
              f"{C['red']}send failed{C['reset']} — check the topic URL and token")
        return 0 if ok else 1
    if not c:
        print(f"{C['yellow']}not configured{C['reset']} — polyctl ntfy setup")
        return 1
    auth = "token=set" if c.get("token") else "token=none"
    print(f"{C['green']}configured{C['reset']} host={ntfy.host(c)} {auth} file={ntfy.CONF}")
    return 0


def _decision_text(rec, cfg=None):
    """A decision as the phone shows it, worded in the project's language (LANGUAGE-OUTPUT).

    `cfg` is the project's config, and without one the machine's choice is read. The keys, and the
    reply typed with them, are the same in either language.
    """
    lines = [f"❓ *{rec['question']}*"]
    if rec.get("context"):
        lines.append(f"\n_{rec['context']}_")
    if rec.get("slice"):
        lines.append("\n" + language.text(cfg, "decision.slice", slice=rec["slice"]))
    for found in rec.get("precedents") or []:
        lines.append("\n" + language.text(cfg, "decision.precedent", project=found["project"], kind=found["kind"],
                                          id=found["id"], outcome=found["outcome"]))
    lines.append("")
    for o in rec["options"]:
        lines.append(f"*{o['key']})* {o['label']}")
    lines.append("\n" + language.text(cfg, "decision.answer", id=rec["id"]))
    return "\n".join(lines)


def _phone_decision(rec, cfg):
    """Send a decision to the phone, a button for each option not answered in words; how many chats got it.

    `polyctl ask`, `polyctl propose` and their MCP tools send it the same way. It raises what the phone
    channel raises, and each caller catches it: the question is recorded whether or not a phone
    hears of it.
    """
    from . import telegram
    keyboard = [[{"text": f"{o['key']}) {o['label'][:40]}", "callback_data": f"{rec['id']}:{o['key']}"}]
                for o in rec["options"] if not o.get("free_text")]
    return telegram.send(_decision_text(rec, cfg), cfg["root"], keyboard=keyboard)


def cmd_recall(cfg, args):
    """What was decided, found or learned before, in every project on this machine (#43)."""
    results = A.recall(" ".join(args.text), cfg["root"], limit=args.limit)
    if not results:
        print(f"{C['dim']}nothing recorded shares those words{C['reset']}")
        return 1
    for found in results:
        when = time.strftime("%Y-%m-%d", time.localtime(found["at"])) if found.get("at") else "—"
        text = " ".join(str(found["text"]).split())
        print(f"{C['b']}{found['project']}{C['reset']}  {when}  {found['kind']} {found['id']}  "
              f"{C['dim']}{found['outcome']}{C['reset']}")
        print(f"   {text[:160]}{'…' if len(text) > 160 else ''}")
        print(f"   {C['dim']}{found['source']}{C['reset']}")
    return 0


def cmd_stats(cfg, args):
    """Slice outcomes across projects, so a process change is judged by what happened (#49)."""
    roots = A.recall_roots(cfg["root"]) if getattr(args, "all", False) else [(A.project_key(cfg["root"]), cfg["root"])]
    # A When from the command line, or text from any other caller, read by the one time syntax (CLI-ROBUST).
    since = A.parse_time(args.since).moment() if getattr(args, "since", None) else None
    until = A.parse_time(args.until).moment() if getattr(args, "until", None) else None
    outcomes = []
    for project, path in roots:
        try:
            outcomes += [o for o in A.slice_outcomes(path, project)
                         if (since is None or (o["landed_at"] or 0) >= since)
                         and (until is None or (o["landed_at"] or 0) < until)]
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"{project}: cannot read outcomes: {exc}; repair this project's evidence before comparing it")
    if not outcomes:
        print(f"{C['dim']}no landed slice with a recorded grant in this window{C['reset']}")
        return 1
    stats = A.outcome_stats(outcomes)

    def show(label, spread, unit=""):
        if spread:
            print(f"  {label:<22} median {spread['median']}{unit}, p90 {spread['p90']}{unit}  "
                  f"{C['dim']}({spread['n']} slices){C['reset']}")

    projects = sorted({o["project"] for o in outcomes})
    print(f"{C['b']}{stats['slices']} slices landed{C['reset']}  {C['dim']}{', '.join(projects)}"
          f"{' · ' + str(stats['waived']) + ' with review waived' if stats['waived'] else ''}{C['reset']}")
    # A slice that landed on a weaker tier is counted under its label, never mixed into the rest (REVIEW-TIERS).
    from . import tiers as T
    for tier, count in (stats.get("tiers") or {}).items():
        if T.weaker(tier):
            print(f"  {'review tier':<22} {count} slice(s) on {C['yellow']}{T.label(tier)}{C['reset']}")
    show("review rounds", stats["rounds"])
    if stats["first_pass_pct"] is not None:
        print(f"  {'approved first time':<22} {stats['first_pass_pct']}%")
    show("ready to landed", stats["hours"], "h")
    show("product lines", stats["product_lines"])
    print(f"  {'defect found later':<22} {stats['defects_pct']}%")
    if getattr(args, "slices", False):
        for o in outcomes:
            print(f"    {o['project']:<14} {o['slice']:<16} {' → '.join(o['verdicts']) or 'waived'}"
                  f"{'  ' + T.label(o.get('tier')) if T.weaker(o.get('tier')) else ''}"
                  f"{'  defect found later' if o['defect_found'] else ''}")
    return 0


def cmd_role(cfg, args):
    """Show the role table, or reassign a role; separation of duties is enforced on assignment (#79)."""
    root = cfg["root"]
    try:
        with open(os.path.join(root, ".polyctl", "config.json"), encoding=UTF8) as fh:
            stored = json.load(fh)
    except (OSError, ValueError):
        stored = {}
    actors, roles, _ = A.role_table(stored or cfg)
    # An assignment made while a slice ran holds once that slice has left running, and waits until
    # then. The table shows what holds, a new assignment is checked against what will hold, and it
    # joins the one that waits: replacing it dropped a reviewer nobody had reassigned (OCT1-FIXES).
    held = A.effective_roles(root, dict(stored or cfg, roles=roles))
    waiting, after = A.pending_roles(root, stored or cfg)
    action = getattr(args, "action", None) or "show"
    if action == "show":
        for role in A.ROLE_BLOCKS:
            actor = held.get(role)
            block = actors.get(actor) or {}
            detail = " · ".join(str(block[key]) for key in ("adapter", "model", "family") if block.get(key))
            print(f"  {role:<12} {C['b']}{actor or '—'}{C['reset']}  {C['dim']}{detail}{C['reset']}")
        if waiting:
            print(f"  {C['yellow']}next{C['reset']}  {waiting} once {after} leaves running")
        return 0
    eventual = dict(held, **waiting)
    new = dict(eventual)
    if action == "set" and args.role == "reviewer" and args.actor not in actors \
            and A.load_adapter(args.actor, root):
        # Name an adapter and a model: the reviewer's invocation is composed from it (#88).
        family = getattr(args, "family", None)
        if A.tool_review_contract(A.load_adapter(args.actor, root)) is not None and getattr(args, "model", None) \
                and not family:
            # A tool reviewer reaches many model families, and a model name is not a family (#86).
            print(f"{C['red']}refused{C['reset']}: {args.actor} runs whichever model it is given; name that "
                  "model's family with --family, so independence from the implementer can be checked")
            return 2
        try:
            route = A.compose_reviewer(args.actor, getattr(args, "model", None), getattr(args, "effort", None), root,
                                       family=family)
        except ValueError as exc:
            print(f"{C['red']}refused{C['reset']}: {exc}")
            return 2
        actors[route["id"]] = route
        args.actor = route["id"]
    if action == "set":
        if args.actor not in actors:
            print(f"{C['red']}no actor {args.actor}{C['reset']}; actors: {', '.join(sorted(actors))}")
            return 2
        new[args.role] = args.actor
    else:
        # A swap names two different roles: with the second left out, or an actor's name in its place, a
        # role of no name was written into the table and the one named was left empty (ROLE-TABLE-2).
        if args.role not in A.ROLE_BLOCKS or args.actor not in A.ROLE_BLOCKS or args.actor == args.role:
            print(f"{C['red']}refused{C['reset']}: polyctl role swap names two different roles of "
                  f"{', '.join(A.ROLE_BLOCKS)}")
            return 2
        new[args.role], new[args.actor] = eventual.get(args.actor), eventual.get(args.role)
    problem = A.assignment_problem(actors, new, S.get(cfg, "repository.kind"), getattr(args, "hotfix", False))
    if problem:
        print(f"{C['red']}refused{C['reset']}: {problem}")
        return 2
    # The reviewer that will hold the role is asked what `polyctl review` and the probe ask, and refused
    # in their words: `polyctl role set` assigned reviewers they then refused (REVIEW-TIERS).
    from . import tiers as T
    trial = dict(cfg)
    for role in ("implementer", "reviewer"):
        if isinstance(actors.get(new.get(role)), dict):
            trial[role] = dict(actors[new[role]], actor=new[role])
    reviewer = actors.get(new.get("reviewer"))
    tier, code, refused = _review_decision(trial, trial["reviewer"]) \
        if isinstance(reviewer, dict) and reviewer.get("argv") else (None, None, None)
    if refused:
        touched = {role for role in A.ROLE_BLOCKS if new.get(role) != eventual.get(role)}
        # A reviewer being assigned is refused whatever the reason. A new implementer is refused, as it
        # was, when both declare one family; one that shares only an engine is refused at review (#79).
        if "reviewer" in touched or code.partition("/")[0] == "family":
            print(f"{C['red']}refused{C['reset']}: {_tier_refusal(refused)}")
            return 2
        print(f"{C['yellow']}note{C['reset']}: {_tier_refusal(refused)}")
    stored = dict(stored, actors=actors)
    running = A.running_slice(root)
    changed = {role: actor for role, actor in new.items() if held.get(role) != actor}
    tiered = f"; the reviewer stands in {T.label(tier)}" if T.weaker(tier) else ""
    if running:
        # Work in flight keeps its actor; the next slice gets the new one.
        stored.update(roles=held, roles_next={"after": running["id"], "roles": changed})
        print(f"takes effect once {running['id']} leaves running: {changed}{tiered}")
    else:
        stored.update(roles=new)
        stored.pop("roles_next", None)
        print(f"assigned: {changed}{tiered}")
    A.write_project_config(root, json.dumps(stored, indent=2, ensure_ascii=False) + "\n")
    # A reassigned role's command is a change nobody has seen, as any write to the configuration is, so a person reads
    # it before a turn or a review starts it (TURN-ARGV, ROUTE-ARGV).
    print(f"{C['dim']}a turn or a review starts a reassigned role's command once a person has read it: "
          f"polyctl harness seen --by <name>{C['reset']}")
    return 0


def _hunter_reading_problems(argv):
    """What keeps a hunter's command from being one that only reads, by the rule a reviewer meets (BUG-HUNTER-2).

    A reviewer is composed from a harness polyctl ships that declares how it runs without tools, with
    those flags; a hunter's command is written by hand. `reviewer_problems` passed a program no
    adapter declares - `sh -c` rewrote a file - and a harness in a writing mode, such as
    `codex exec -s workspace-write`. So the command must run a harness polyctl ships, one able to
    review, with every flag its `options.trust_none` names (`A.reading_problems`), as a reviewer's
    route must where a review starts it (REVIEWER-REACH-2).
    """
    return A.reading_problems(argv)


def cmd_hunt(cfg, args):
    """A scheduled, read-only bug hunt over a bounded slice of the tree; leads go to the architect (#45).

    It never writes to the repository, never holds or influences a grant, and never
    raises a human alarm: a lead is a mail the architect triages or discards. A repeat
    is suppressed by fingerprint and a discard is remembered.
    """
    from . import allowlist
    root = cfg["root"]
    action = getattr(args, "action", None) or "run"
    if action == "discard":
        if not getattr(args, "fingerprint", None):
            print("usage: polyctl hunt discard <fingerprint>")
            return 2
        A.hunter_record(root, "discarded", fingerprint=args.fingerprint, by=A.invoking_role() or "person")
        print(f"discarded {args.fingerprint}; it is not sent again")
        return 0
    if action == "status":
        rows = A.hunter_rows(root)
        runs = [row for row in rows if row.get("event") == "run"]
        sent = sum(1 for row in rows if row.get("event") == "sent")
        discarded = sum(1 for row in rows if row.get("event") == "discarded")
        print(f"{len(runs)} hunt(s), {sent} lead(s) sent, {discarded} discarded"
              + (f", last {time.strftime('%d %b %H:%M', time.localtime(runs[-1]['at']))}" if runs else ""))
        return 0
    argv = S.get(cfg, "hunter.argv")
    if not argv:
        print(f"{C['yellow']}no hunter configured{C['reset']}: `hunter.argv` in .polyctl/config.json, read-only, "
              "a different family from the implementer where one is available")
        return 2
    # A hunter command no person has accepted starts nothing, judged as this run read it (ROUTE-ARGV).
    A.hold_unseen_routes(root, cfg)
    unseen = cfg.get("_unseen") if isinstance(cfg.get("_unseen"), dict) else {}
    if unseen.get("hunter"):
        print(f"{C['red']}refused{C['reset']}: {A.unseen_route_text('hunter', unseen['hunter'])}")
        return 2
    # The hunter is held to a reviewer's pin: the mode and the tools its adapter pins for one (GRANTS-PINNED).
    argv, pinned = A.pinned_argv(argv, "reviewer")
    if pinned:
        print(f"{C['dim']}the hunter's command names no {' or '.join(part for part in pinned if part.startswith('-'))}; "
              f"polyctl appends {' '.join(pinned)}, as its adapter pins for a reviewer{C['reset']}")
    problems = allowlist.reviewer_problems(argv) + _hunter_reading_problems(argv)
    if problems:
        print(f"{C['red']}refused{C['reset']}: the hunter must not be able to write — {'; '.join(problems)}")
        return 2
    # And it runs its shipped adapter's own program, never one named from where it starts or left in this
    # repository (ROUTE-ARGV).
    refused = A.route_refusal("hunter", None, argv, root=root,
                              resolved=str(argv[0]) if os.path.isabs(str(argv[0])) else None)
    if refused:
        print(f"{C['red']}refused{C['reset']}: {refused}")
        return 2
    passed_over = []
    pieces, cursor = A.hunt_slice(root, cfg, passed_over)
    if passed_over:
        # Said, not skipped in silence: a file this large is never read by a hunt (BUG-HUNTER-3).
        print(f"{C['dim']}passed over {len(passed_over)} file(s) larger than hunter.max_file_kb "
              f"({S.get(cfg, 'hunter.max_file_kb')} KB): {', '.join(A.shown_text(path) for path in passed_over)}"
              f"{C['reset']}")
    if not pieces:
        print("nothing tracked to hunt in")
        return 0
    files = [(path, text) for path, text, _, _, _ in pieces]
    # A piece of a file larger than one hunt says which lines it is, so a lead's line is the file's (BUG-HUNTER-3).
    parts = [[path, first, last, total] for path, _, first, last, total in pieces if (first, last) != (1, total)]
    # The hunter is told in the project's language, and a lead is read in one shape in either (LANGUAGE-PROMPTS).
    prompt = language.text(cfg, "prompt.hunt", categories=", ".join(A.HUNT_CATEGORIES)) + "".join(
        "\n--- " + (path if (first, last) == (1, total) else language.text(
            cfg, "prompt.hunt-part", path=path, first=first, last=last, total=total)) + f" ---\n{text}"
        for path, text, first, last, total in pieces)
    # A slice of files can outgrow one argument; past that the prompt goes where the hunter's
    # adapter declares, or the hunt is refused as a configuration (PROMPT-CHANNEL).
    plan, refused = A.prompt_plan(argv, prompt, A.block_adapter({"argv": argv}))
    if refused:
        A.hunter_record(root, "run", files=[path for path, _ in files], cursor=cursor, ok=False, reason=refused,
                        leads=0, sent=0, hunter=S.get(cfg, "hunter.id"), **({"parts": parts} if parts else {}))
        print(f"{C['red']}refused{C['reset']}: {refused}")
        return 2
    # Found as a reviewer's program is, on the path polyctl searches and never inside the repository: started by name, it
    # was whatever the platform found first, the current directory among the places Windows looks (ROUTE-ARGV).
    run = [part.replace("{prompt}", prompt) for part in plan["argv"]]
    exe, _ = _reviewer_resolve_binary(root, run[0])
    if exe:
        run[0] = exe
        result = _run_reviewer(root, run, _review_timeout(cfg), label=S.get(cfg, "hunter.id"),
                               **({"channel": plan} if plan["channel"] != "argument" else {}))
    else:
        result = {"ok": False, "out": "", "reason": f"{argv[0]} is not installed on any path polyctl searches, or only "
                                                    "inside this repository, which an agent writes"}
    leads = A.parse_leads(result.get("out")) if result.get("ok") else []
    # What a hunt sends is chosen, mailed and recorded sent under one lock: two hunts at once each read the
    # leads already sent before either recorded its own, both sent one lead, and in the same minute the
    # second wrote its mail over the first's (LEADS-OPS).
    from .storage import _exclusive_lock
    with _exclusive_lock(os.path.join(root, ".polyctl", "hunter.lock"), timeout=60):
        known = A.hunter_known(root)
        fresh = []
        for lead in leads:
            if lead["fingerprint"] not in known and lead["fingerprint"] not in {f["fingerprint"] for f in fresh}:
                fresh.append(lead)
        fresh = fresh[:S.get(cfg, "hunter.max_leads")]
        A.hunter_record(root, "run", files=[path for path, _ in files], cursor=cursor, ok=bool(result.get("ok")),
                        reason=result.get("reason") or None, leads=len(leads), sent=len(fresh),
                        hunter=S.get(cfg, "hunter.id"), **({"parts": parts} if parts else {}))
        if not result.get("ok"):
            print(f"{C['yellow']}hunt did not run{C['reset']}: {result.get('reason')}")
            return 3
        if fresh:
            _, architect = A.mail_names(cfg)
            # The first lead's fingerprint names the mail: a second hunt in the same minute wrote over the first
            # one's, and its leads, recorded as sent, were never sent again (BUG-HUNTER-2).
            name = (f"{datetime.now():%Y%m%d-%H%M}-hunter-to-{architect}-LEADS-{A.safe_slug(fresh[0]['path'])}"
                    f"-{fresh[0]['fingerprint'][:8]}.md")
            body = [f"# {len(fresh)} lead(s) from the bug hunter", "",
                    "Leads, not verdicts: triage each into a backlog row or discard it with `polyctl hunt discard <id>`.",
                    ""]
            body += [f"- [{lead['category']}] {lead['path']}:{lead['line']} {lead['symbol']} — {lead['finding']}  "
                     f"(`{lead['fingerprint']}`)" for lead in fresh]
            name = A.write_mail(root, cfg, name, "\n".join(body) + "\n", {"kind": "leads", "class": "needs-read",
                                                                   "from": "hunter", "to": architect})
            for lead in fresh:
                A.hunter_record(root, "sent", fingerprint=lead["fingerprint"], mail=name, path=lead["path"],
                                category=lead["category"])
    print(f"hunted {len(files)} file(s): {len(leads)} lead(s), {len(fresh)} new")
    return 0


def cmd_content(cfg, args):
    """Borrow third-party skills, steering and agents pinned to a commit, text only; verify them (#14, #15)."""
    from . import skillkit
    root = cfg["root"]
    if args.action == "verify":
        drift = A.verify_content(root)
        for line in drift:
            print(f"  {C['red']}·{C['reset']} {line}")
        print(f"{C['green']}vendored content matches its pins{C['reset']}" if not drift else f"{len(drift)} file(s) drifted")
        return 1 if drift else 0
    source, _, pin = (args.spec or "").rpartition("@")
    # A caller that predates steering and agents hands skills alone.
    # Each read by its name: the split proof reads no attribute named at run time (#111).
    given = {"skills": getattr(args, "skills", None), "steering": getattr(args, "steering", None),
             "agents": getattr(args, "agents", None)}
    chosen = {kind: [name.strip() for name in (given.get(kind) or "").split(",") if name.strip()]
              for kind, _ in A.CONTENT_KINDS}
    if not source or not any(chosen.values()):
        print("usage: polyctl content add <source>@<40-character commit> [--skills a,b] [--steering c,d] [--agents e,f] "
              "[--from <dir>] [--harness <adapter>,<adapter>] [--dry-run]")
        return 2
    harnesses = [name.strip() for name in (args.harness or "").split(",") if name.strip()] \
        or sorted(skillkit.detect_agents(root)[1])
    dry_run = bool(getattr(args, "dry_run", False))
    try:
        plan = A.vendor_content(root, source, pin, harnesses, base=getattr(args, "base", None) or "",
                                dry_run=dry_run, **chosen)
    except (ValueError, RuntimeError, OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        print(f"{C['red']}not vendored{C['reset']}: {exc}")
        return 2
    written = not (dry_run or plan["refused"])
    for item in plan["items"]:
        print(f"{C['green'] if written else C['b']}{'vendored' if written else 'would vendor'}{C['reset']} "
              f"{dict(A.CONTENT_KINDS)[item['kind']]} {item['name']}@{pin[:12]} → "
              f"{', '.join(sorted(item['files'])) or 'nothing'}")
        for path, why in item["skipped"]:
            print(f"  {C['dim']}skipped {path} ({why}){C['reset']}")
        for target, why in item["unsupported"]:
            print(f"  {C['yellow']}unsupported {target} ({why}){C['reset']}")
        for note in item["notes"]:
            print(f"  {C['dim']}{note}{C['reset']}")
    for path, why in plan["hooks"]:
        print(f"{C['dim']}skipped {path} ({why}){C['reset']}")
    for why in plan["refused"]:
        print(f"{C['red']}refused{C['reset']} {why}")
    if plan["refused"]:
        print(f"{C['red']}not vendored{C['reset']}: nothing was written")
        return 2
    if dry_run:
        print(f"{C['dim']}dry run: nothing was written{C['reset']}")
    return 0


def cmd_room(cfg, args):
    """Pending and consumed messages in every registered project that mention the words (#80, ADMIN-FINDINGS-1)."""
    query = args.text if isinstance(args.text, str) else " ".join(args.text or [])
    if not str(query or "").strip():
        print(f"{C['red']}refused{C['reset']}: room search requires a non-empty query")
        return 2
    found = A.room_search(query, cfg["root"], limit=None)
    shown = found[:20]
    for row in shown:
        when = time.strftime("%Y-%m-%d", time.localtime(float(row.get("at") or 0)))
        state = row.get("state") or "consumed"
        summary = f"  {A.shown_text(row['summary'])}" if row.get("summary") else ""
        print(f"{C['b']}{A.shown_text(row['project'])}{C['reset']}  {state}  {when}  {A.shown_text(row['id'])}  "
              f"{C['dim']}{A.shown_text(row.get('from') or '?')} → {A.shown_text(row.get('to') or '?')}{C['reset']}"
              f"{summary}")
    if len(found) > len(shown):
        print(f"{C['dim']}... and {len(found) - len(shown)} more{C['reset']}")
    if not found:
        print(f"{C['dim']}no stored message mentions that{C['reset']}")
    return 0 if found else 1


def cmd_split_check(cfg, args):
    """Is the staged candidate a pure move? Every moved definition byte for byte, nothing else changed (#44)."""
    try:
        result = A.split_moves(cfg["root"])
    except RuntimeError as exc:
        print(f"{C['red']}cannot read the candidate{C['reset']}: {exc}")
        return 2
    for name, source, target in result["moved"]:
        print(f"  {C['green']}moved{C['reset']}  {name}  {C['dim']}{source} → {target}{C['reset']}")
    for problem in result["problems"]:
        print(f"  {C['red']}·{C['reset']} {problem}")
    print(f"{C['green']}a pure move{C['reset']}: {len(result['moved'])} definition(s), byte for byte"
          if not result["problems"] else f"{C['red']}not a pure move{C['reset']}")
    return 1 if result["problems"] else 0


def cmd_ask(cfg, args):
    """Pose a decision the implementer cannot make for itself.

    A blocker written as prose costs minutes to answer from a phone. The same
    blocker as a question with options costs one tap, and that difference decides
    whether a run survives the hours when nobody is at a desk.
    """
    root = cfg["root"]
    if getattr(args, "codebase", False):
        # A question to the code goes to a provider and comes back cited, or not at all (#81).
        try:
            found = A.ask_codebase(root, cfg, args.question or "")
        except ValueError as exc:
            print(f"{C['yellow']}not answered{C['reset']}: {exc}")
            return 2
        print(found["answer"])
        for item in found["citations"]:
            print(f"  {C['dim']}{item['file']}{':' + str(item['lines']) if item.get('lines') else ''}{C['reset']}")
        return 0
    cfg = _coordination_cfg(cfg, args)
    root = cfg["root"]
    if args.question is None:
        print(f"usage: {C['b']}polyctl ask \"question\" \"option a\" \"option b\" …{C['reset']}")
        return 0
    try:
        rec = A.ask(root, args.question, args.options or [], context=args.context,
                    slice_id=args.slice, cfg=cfg,
                    asked_by=getattr(args, "asked_by", None),
                    addressee=getattr(args, "addressee", None))
    except ValueError as exc:
        print(f"{C['red']}not asked{C['reset']}: {exc}")
        return 2
    print(f"{C['b']}{rec['id']}{C['reset']}  {rec['question']}")
    for o in rec["options"]:
        print(f"   {C['b']}{o['key']}){C['reset']} {o['label']}")
    for found in rec.get("precedents") or []:
        print(f"   {C['yellow']}asked or decided before{C['reset']}: {found['project']} {found['kind']} "
              f"{found['id']} — {found['outcome']}  {C['dim']}{found['source']}{C['reset']}")
    try:
        n = _phone_decision(rec, cfg)
        print(f"\n{C['dim']}sent to {n} chat(s){C['reset']}" if n else
              f"\n{C['dim']}no phone channel configured — answer with "
              f"`polyctl answer {rec['id']} <key>`{C['reset']}")
    except Exception as e:
        print(f"\n{C['dim']}phone delivery skipped: {e}{C['reset']}")
    return 0


def cmd_answer(cfg, args):
    """Answer a pending decision from the terminal.

    Only an option the question offers is taken, and a question answered once keeps its
    answer unless --change replaces it; the replaced answer stays in the record (CLI-ROBUST).
    """
    cfg = _coordination_cfg(cfg, args)
    if getattr(args, "close", False):
        try:
            rec = A.close_decision(cfg["root"], args.id, by=A.invoking_role() or "person",
                                   why=getattr(args, "why", None) or (" ".join(args.value) if getattr(args, "value", None) else None))
        except A.AnswerRefused as exc:
            print(f"{C['red']}not closed{C['reset']}: {exc}")
            return 2
        if not rec:
            print(f"{C['red']}no such decision{C['reset']} {args.id}")
            return 1
        print(f"{C['green']}closed{C['reset']} {rec['id']}")
        return 0
    if not getattr(args, "value", None):
        print(f"usage: {C['b']}polyctl answer <ID> <key> [text] [--change] | polyctl answer <ID> --close [--why <text>]{C['reset']}")
        return 2
    user, interactive = A._login_and_terminal()
    try:
        rec = A.answer(cfg["root"], args.id, " ".join(args.value), by="terminal",
                       change=getattr(args, "change", False), user=user, interactive=interactive)
    except A.AnswerRefused as exc:
        print(f"{C['red']}not answered{C['reset']}: {exc}")
        return 2
    if not rec:
        print(f"{C['red']}no such decision{C['reset']} {args.id}")
        return 1
    rows = rec.get("answers") or []
    if len(rows) > 1:
        print(f"{C['green']}changed{C['reset']} {rec['id']}: {rows[-2].get('answer')} → {rec['answer']}")
    else:
        print(f"{C['green']}answered{C['reset']} {rec['id']}: {rec['answer']}")
    if rec.get("proposal"):
        # The answer is the decision; the change itself is a person's edit, which no polyctl command makes (RULE-PROPOSALS).
        print(f"  {C['dim']}rule proposal {rec['proposal']}: polyctl writes no rule file; polyctl proposals --all shows it "
              f"with this answer{C['reset']}")
    return 0


def cmd_decisions(cfg, args):
    """Open and recently answered questions."""
    cfg = _coordination_cfg(cfg, args)
    if getattr(args, "close", None):
        try:
            rec = A.close_decision(cfg["root"], args.close, by=A.invoking_role() or "person",
                                   why=getattr(args, "why", None))
        except A.AnswerRefused as exc:
            print(f"{C['red']}not closed{C['reset']}: {exc}")
            return 2
        if not rec:
            print(f"{C['red']}no such decision{C['reset']} {args.close}")
            return 1
        print(f"{C['green']}closed{C['reset']} {rec['id']}")
        return 0
    rows = A.decisions(cfg["root"])
    if not rows:
        print(f"{C['dim']}No decisions recorded.{C['reset']}")
        return 0
    for r in sorted(rows, key=lambda x: x["asked_at"], reverse=True)[:args.n]:
        age = int((time.time() - r["asked_at"]) / 60)
        route = ""
        if r.get("asked_by") or r.get("addressee"):
            route = f" {A.shown_text(r.get('asked_by') or '?')} → {A.shown_text(r.get('addressee') or '?')}"
        if r["state"] in ("open", A.PROPOSED):
            # A rule proposal's question waits for a person, and parks no slice (RULE-PROPOSALS).
            label = "OPEN" if r["state"] == "open" else "PROPOSED"
            whose = f", rule proposal {A.shown_text(r['proposal'])}: a person's to decide" if r.get("proposal") else ""
            print(f"{C['yellow']}{label}{C['reset']}{' ' * (9 - len(label))}{C['b']}{A.shown_text(r['id'])}{C['reset']}  "
                  f"{A.shown_text(r['question'])}  {C['dim']}{age}m{route}{whose}{C['reset']}")
            for o in r["options"]:
                print(f"           {C['dim']}{A.shown_text(o['key'])}){C['reset']} {A.shown_text(o['label'])}")
        elif r["state"] == "closed":
            why = f": {A.shown_text(r['closed_why'])}" if r.get("closed_why") else ""
            by = A.shown_text(r.get("closed_by") or "person")
            print(f"{C['dim']}closed   {C['reset']}{C['b']}{A.shown_text(r['id'])}{C['reset']}  "
                  f"{A.shown_text(r['question'])}  {C['dim']}({by}{why}){route}{C['reset']}")
        else:
            ans_rows = r.get("answers") or []
            was = f"; was {A.shown_text(ans_rows[-2].get('answer'))}" if len(ans_rows) > 1 else ""
            who = r.get("answered_role") or r.get("answered_by") or "unknown"
            if "answered_interactive" in r:
                mode_tag = ", interactive" if r.get("answered_interactive") else ", non-interactive"
            else:
                mode_tag = ""
            print(f"{C['green']}answered{C['reset']} {C['b']}{A.shown_text(r['id'])}{C['reset']}  "
                  f"{A.shown_text(r['question'])}  {C['dim']}→ {A.shown_text(r['answer'])} "
                  f"({A.shown_text(who)}{mode_tag}{was}){route}{C['reset']}")
    return 0


def _proposal_evidence_line(proposal):
    """What a proposal was measured beside, in the words `polyctl stats` uses (RULE-PROPOSALS)."""
    evidence = proposal.get("evidence") or {}
    stats = evidence.get("stats") or {}
    if evidence.get("unread"):
        return f"evidence: none, the review ledger could not be read when it was proposed ({evidence['unread']})"
    if not stats.get("slices"):
        return "evidence: no slice had landed to measure it beside"
    rounds = (stats.get("rounds") or {}).get("median")
    reviewed = stats["slices"] - (stats.get("waived") or 0)
    parts = [f"the last {stats['slices']} landed slice(s), {reviewed} of them reviewed"]
    if stats.get("first_pass_pct") is not None:
        parts.append(f"{stats['first_pass_pct']}% of those approved first time")
    if rounds is not None:
        parts.append(f"median {rounds} review round(s)")
    if stats.get("defects_pct") is not None:
        parts.append(f"{stats['defects_pct']}% of all {stats['slices']} with a defect found later")
    return "evidence: " + ", ".join(parts)


def _rule_file_since(root, proposal):
    """Whether the rule file a proposal names still holds the bytes it was proposed against."""
    try:
        _, digest = A.proposal_rule_file(root, proposal["rule_file"])
    except (A.ProposalRefused, OSError):
        return "gone since it was proposed"
    return ("unchanged" if digest == proposal.get("rule_digest") else "changed") + " since it was proposed"


def cmd_propose(cfg, args):
    """An agent proposes a change to a rule it works under, instead of editing it (RULE-PROPOSALS).

    The proposal goes to the decision ledger with who made it, why, the rule file and the
    outcomes of the project's last landed slices, and its question to a person through the
    decision flow, and to the phone when one is set up. It writes no rule file, and neither
    does the answer. Exit 2 when it is refused; 0 when it is recorded, or when the same change
    stands open already and nothing new is recorded.
    """
    cfg = _coordination_cfg(cfg, args)
    if not (args.why or "").strip():
        print("--why is required: what went wrong under the rule as it stands; a proposal without a reason "
              "cannot be judged")
        return 2
    try:
        proposal, question, created = A.propose(cfg["root"], cfg, " ".join(args.text), args.why,
                                                 rule_file=args.rule_file, via="cli")
    except A.ProposalRefused as exc:
        print(f"{C['red']}not proposed{C['reset']}: {exc}")
        return 2
    did = proposal["question"]
    if not created:
        print(f"{C['yellow']}proposed already{C['reset']} {proposal['id']}, open for a person as {did}; "
              "nothing new was recorded")
        return 0
    print(f"{C['green']}proposed{C['reset']} {proposal['id']}  →  {did}, for a person to decide")
    print(f"   {C['dim']}{_proposal_evidence_line(proposal)}{C['reset']}")
    print(f"   {C['dim']}accept: polyctl answer {did} a · reject: polyctl answer {did} b · in words: polyctl answer {did} x <text>"
          f"{C['reset']}")
    print(f"   {C['dim']}no rule file was written: work on under the rule as it stands{C['reset']}")
    try:
        n = _phone_decision(question, cfg)
        print(f"   {C['dim']}sent to {n} chat(s){C['reset']}" if n else
              f"   {C['dim']}no phone channel configured{C['reset']}")
    except Exception as exc:
        print(f"   {C['dim']}phone delivery skipped: {exc}{C['reset']}")
    return 0


def cmd_proposals(cfg, args):
    """The rule proposals waiting for a person, newest first; --all adds the decided ones (RULE-PROPOSALS).

    One whose question's file is gone is shown with them: nobody can answer it any more, and
    dropping it from the list would lose it silently.
    """
    cfg = _coordination_cfg(cfg, args)
    root = cfg["root"]
    rows = A.proposals(root)
    shown = rows if args.all else [p for p in rows if p["state"] in ("open", "missing")]
    if not shown:
        print(f"{C['dim']}No {'' if args.all else 'open '}rule proposals.{C['reset']}")
        return 0
    for p in list(reversed(shown))[:args.n]:
        author = p.get("by") if isinstance(p.get("by"), dict) else {}
        who = (f"{author.get('actor')} ({author['role']})" if author.get("role")
               else f"a caller polyctl did not start ({p.get('via')})")
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(p["at"])) if p.get("at") else "—"
        tone = C["yellow"] if p["state"] == "open" else C["red"] if p["state"] == "missing" else C["green"]
        print(f"{tone}{p['state'].upper():<9}{C['reset']}{C['b']}{p['id']}{C['reset']}  {when}  {who}")
        print(f"   {p.get('text')}")
        print(f"   {C['dim']}why: {p.get('why')}{C['reset']}")
        if p.get("rule_file"):
            print(f"   {C['dim']}rule file: {p['rule_file']}, {_rule_file_since(root, p)}{C['reset']}")
        print(f"   {C['dim']}{_proposal_evidence_line(p)}{C['reset']}")
        did = p.get("question")
        if p["state"] == "open":
            print(f"   accept: polyctl answer {did} a · reject: polyctl answer {did} b")
        elif p["state"] == "missing":
            print(f"   {C['red']}its question {did} is gone{C['reset']}: propose it again to ask a person")
        else:
            answered = (time.strftime("%Y-%m-%d %H:%M", time.localtime(p["answered_at"]))
                        if p.get("answered_at") else "—")
            who = p.get("answered_by")
            if p.get("answered_user"):
                who = f"{who}, login {p['answered_user']}, " + ("a terminal attached" if p.get("answered_interactive")
                                                               else "no terminal attached")
            print(f"   → {p.get('answer')}  {C['dim']}({who}, {answered}, {did}){C['reset']}")
    return 0


def _handoff_head(text):
    """What of a handoff note goes to the phone: everything above what a successor can do.

    The note is written in the project's language; the heading is looked for in every language, as a
    marker is (LANGUAGE-OUTPUT).
    """
    for heading in language.forms("handoff-successor"):
        text = text.split(heading)[0]
    return text


def cmd_handoff(cfg, args):
    """Write down everything a successor needs, and send it.

    The centre running out of quota does not break delivery — reports are written
    before the quota gate and the transport is HTTP, so a question still reaches a
    phone when the architect is dead. What breaks is that nobody decides, and the
    person who could is handed "out of quota" and nothing else.

    So say what is actually stopped, what it is waiting on, and what would move it.
    Twice in one day here the state that would have unblocked a run existed only
    inside a conversation nobody else could reach; this is that state, on disk,
    where the next actor — a human, a fresh architect, tomorrow's session — can
    pick it up.
    """
    root = cfg["root"]
    impl = cfg.get("implementer") or {}
    adapter = A.load_adapter(impl.get("adapter", "")) if impl else {}
    bd = A.board(root)
    g = A.git_state(root)
    opens = A.decisions(root, "open")
    revs = A.reviews(root, cfg["reviews"], limit=1)
    # The implementer's own account, asked of the package's lookup for its adapter: whether to
    # read one was decided by a layer the implementer can write, and the first shipped
    # adapter's account was read whatever it ran (ACCOUNT-READERS).
    ident = A.implementer_adapter_id(cfg) if impl else ""
    readable = bool(A.usage_api(ident))
    acct = A.account_usage(adapter_id=ident) if readable else None
    state, age, doing = A.busy(cfg, adapter) if impl else ("unknown", None, "")

    # In the project's language, as a person reads it (LANGUAGE-OUTPUT).
    lines = [language.text(cfg, "handoff.title", project=cfg.get("project") or os.path.basename(root)),
             f"_{datetime.now():%Y-%m-%d %H:%M}_", ""]
    if args.reason:
        lines += [language.text(cfg, "handoff.reason", reason=args.reason), ""]

    lines += [language.text(cfg, "handoff.now"), language.text(cfg, "handoff.implementer", state=state)
              + (language.text(cfg, "digest.last-write", minutes=age // 60) if age is not None else ""),
              f"- HEAD `{(g['log'][0] if g['log'] else '?')[:60]}`",
              language.text(cfg, "handoff.git", dirty=len(g["dirty"]), ahead=g["ahead"],
                            behind=g["behind"] if g.get("behind") is not None else "?",
                            base=g.get("base") or language.text(cfg, "handoff.no-remote"))]
    if revs:
        lines.append(language.text(cfg, "handoff.last-review", verdict=revs[0][1], name=revs[0][0]))
    if doing:
        lines.append(language.text(cfg, "handoff.saying", doing=doing[:200]))
    if impl and not readable:
        lines.append(language.text(cfg, "handoff.credit", credit=_no_account(ident)))
    elif acct and not acct.get("error") and not acct.get("expired") and acct.get("limit"):
        left = language.text(cfg, "digest.left", n=f"{acct['limit'] - acct['used']:,.0f}")
        lines.append(language.text(cfg, "handoff.credit",
                                   credit=f"{acct['used']:,.0f} / {acct['limit']:,.0f} ({left})"))

    if opens:
        lines += ["", language.text(cfg, "handoff.open-decisions")]
        for d in opens:
            lines.append(f"- `{d['id']}` {d['question']}")
            for o in d["options"]:
                lines.append(f"    - `{d['id']} {o['key']}` → {o['label']}")

    if bd["blocked"]:
        lines += ["", "## Blocked"]
        for it in bd["blocked"]:
            lines.append(f"- **{it['id']}** {it['title']} — "
                         f"{it['notes'].get('needs', language.text(cfg, 'handoff.no-reason'))}")
    if bd["running"]:
        lines += ["", language.text(cfg, "handoff.running")]
        for it in bd["running"]:
            lines.append(f"- **{it['id']}** {it['title']}")
    if bd["queued"]:
        lines += ["", language.text(cfg, "handoff.next", n=len(bd["queued"])),
                  f"- **{bd['queued'][0]['id']}** {bd['queued'][0]['title']}"]

    lines += ["", language.text(cfg, "handoff.successor", heading=language.marker(cfg, "handoff-successor"))]

    text = "\n".join(lines)
    # Named in the project's language; a note named in either is listed and read the same (LANGUAGE-FILES).
    kind = language.marker(cfg, "handoff-kind")
    # The writer allocates the final name, including when another handoff takes it meanwhile (SECRETS-2).
    name = f"{datetime.now():%Y%m%d-%H%M}-{A.mail_names(cfg)[1]}-to-anyone-{kind}.md"
    # As every mail polyctl writes: an envelope with its roles, scanned for credentials, mirrored in the mail
    # ledger. The note was written past write_mail, and so were none of those (ROLE-TABLE-2).
    name = A.write_mail(root, cfg, name, text + "\n",
                 {"kind": kind, "class": "needs-read", "from": A.mail_names(cfg)[1], "to": "anyone"})
    path = os.path.join(root, cfg["mailbox"], name)
    print(text)

    if not args.no_send:
        try:
            from . import telegram
            n = telegram.send(_handoff_head(text)[:3800], root)
            print(f"\n{C['dim']}sent to {n} chat(s) · saved to "
                  f"{os.path.relpath(path, root)}{C['reset']}")
        except Exception as e:
            print(f"\n{C['dim']}saved; phone delivery skipped: {e}{C['reset']}")
    return 0
