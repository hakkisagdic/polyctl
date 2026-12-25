"""Status: the status screen, watch, fleet, tail, mail and events commands.

A part of src/polyctl/cli.py (#44): moved out byte for byte and run in its namespace by `_part`,
where it stood; it is not importable on its own.
"""


def _ctx(cfg):
    root = cfg["root"]
    impl = cfg.get("implementer") or {}
    adapter = A.load_adapter(impl.get("adapter", ""), root) if impl else {}
    return root, impl, adapter


def _bar(pct, width=20):
    filled = max(0, min(width, int(pct / (100 / width))))
    col = C["red"] if pct > 85 else C["yellow"] if pct > 70 else C["green"]
    return f"{col}{'█' * filled}{'░' * (width - filled)}{C['reset']} {pct:.0f}%"


def _checkout_position(g):
    """One line for where a checkout stands: never an ahead count on its own (#89)."""
    if g.get("base") is None:
        return f"{C['yellow']}no remote default branch to compare against{C['reset']}"
    text = f"{C['dim']}{g['ahead']} ahead / {g['behind']} behind {g['base']}{C['reset']}"
    if g.get("merged"):
        return text + f"  {C['yellow']}already merged; this checkout is {g['behind']} commits old{C['reset']}"
    if g.get("behind"):
        return text + f"  {C['yellow']}behind{C['reset']}"
    return text


def _idle_answer_text(idle, now=None):
    """How long the implementer has had nothing to do, and what would change that (#96)."""
    since = idle.get("since") or 0
    minutes = max(0, int(((now or time.time()) - since) / 60))
    return (f"since {time.strftime('%H:%M', time.localtime(since))} ({minutes // 60}h {minutes % 60}m): "
            "answered a nudge without changing anything; waiting for the board, the backlog, "
            "a decision or mail")


def _window_label(hours):
    return f"{hours:g}h" if hours < 48 else f"{hours / 24:g}d"


def _throughput_lines(tp):
    """The throughput section as two plain lines: the counts, then the state and why (#91)."""
    counts = (f"staged {tp['staged']} · landed {tp['landed']} · decisions {tp['decisions_asked']} asked, "
              f"{tp['decisions_open']} waiting")
    if tp.get("oldest_open_minutes") is not None:
        counts += f" (oldest {tp['oldest_open_minutes'] // 60}h {tp['oldest_open_minutes'] % 60}m)"
    stall = tp.get("stall")
    if tp["state"] == "stalled" and stall:
        paths = ", ".join(stall["paths"][:3]) + (" …" if len(stall["paths"]) > 3 else "")
        state = (f"stalled {stall['minutes'] // 60}h {stall['minutes'] % 60}m on a staged candidate "
                 f"({paths or 'no paths recorded'}) — {stall['reason']}")
    else:
        state = {"landing": "landing: candidates are reaching commits",
                 "staging": "staging: candidates verified, none landed yet",
                 "busy": "busy: the implementer took turns and staged nothing",
                 "idle": "idle: no turns in this window"}[tp["state"]]
    return counts, state


def _session_facts(state):
    """A role's session as the JSON documents name it: its id, how polyctl found it, and why it could not (JSON-OUTPUT)."""
    return {"id": state.get("session"), "how": state.get("how"), "why": state.get("why")} if state else None


def _unresolved_session(seconds, session):
    """The session polyctl could not resolve, when that is why no transcript was read; None otherwise.

    An `auto` polyctl could not resolve says why, where it would read as a transcript gone missing
    (SESSION-IDENTITY).
    """
    return session if seconds is None and session and not session["id"] and session["why"] else None


def status_facts(cfg, msg_count=8, window_hours=24.0, shown=False):
    """What the status panel shows, read once: `render` draws it and `polyctl status --json` prints it (JSON-OUTPUT).

    docs/surfaces.md lists the keys. What the panel reads only for an implementer - its session,
    telemetry, problems, throughput and messages - is null or empty without one, and the workspaces
    a person could point polyctl at instead are read only then. The reads run in the panel's order.

    `shown` is for the panel, whose banner puts the urgent messages in front of its reader: naming
    them records them as seen, as drawing them always did (#30), before the unseen ones are read.
    The document records nothing, as `polyctl_status` records nothing. A program reads it - a status bar,
    a scheduled job - under whatever POLYCTL_ROLE it inherited, and a message recorded as seen by a
    reader who never saw it would never climb the watchdog's ladder.
    """
    root, impl, adapter = _ctx(cfg)
    facts = {"project": cfg.get("project") or os.path.basename(root), "root": root, "at": int(time.time()),
             "implementer": None, "workspaces": None, "telemetry": None, "problems": None}
    if project_mode(cfg) == "lite":
        facts["mode"] = "lite"
        facts["enforcement"] = ENFORCEMENT_OFF_LITE_LINE
    else:
        push_guard = _push_guard_status_line(_polyctl_hook_inventory(root))
        if push_guard is not None:
            facts["push_guard"] = push_guard
    recs = []
    if impl:
        state, age, desc = A.busy(cfg, adapter)
        session = _session_facts(A.session_state(cfg, "implementer"))
        # The agent may be writing in a secondary project; the panel says where (#22).
        elsewhere = A.working_elsewhere(cfg, S.get(cfg, "watchdog.idle_minutes") * 60) \
            if state in ("stopped", "idle", "slowing") else None
        facts["implementer"] = {
            "adapter": impl.get("adapter"), "state": state, "seconds_since_write": age, "doing": desc,
            "session": session,
            "working_elsewhere": {"name": elsewhere["name"], "root": elsewhere["root"],
                                  "seconds_since_write": int(elsewhere["age"])} if elsewhere else None}
        msgs_path, _ = A.session_paths(cfg)
        recs = A.read_tail(msgs_path, 12_000_000) if msgs_path else []
        tel = A.telemetry(recs, adapter, msgs_path)
        last = tel.get("last")
        facts["telemetry"] = {
            "context_percent": tel.get("ctx"), "cost_unit": tel.get("unit"), "turns": tel.get("turns"),
            "cost_total": tel.get("total"), "cost_average": tel["total"] / max(1, tel["turns"]) if last else None,
            "cost_delegated": tel.get("delegated"),
            "last_turn_cost": last[0] if last else None, "last_turn_tool_calls": last[1] if last else None,
            # keyflip's provider windows are the machine's, never the implementer's own pool. Read by the command
            # the package's adapter declares, never one a layer the implementer writes declares (TRIAGE-HIGHS).
            "machine_quota": A.quota(A.metered_adapter(cfg))}
        nudge_err = A.last_nudge_error(root)
        errs = A.recent_errors(recs, 2, adapter)
        spin = A.spinning(root)
        from .watchdog import load_state as _load_state
        idle_answer = (_load_state(root) or {}).get("idle_answer")
        facts["problems"] = {
            "nothing_to_do_since": (idle_answer.get("since") or 0) if idle_answer else None,
            "spinning_minutes": spin,
            "nudge_error": {"at": nudge_err.get("at", 0), "code": nudge_err.get("code"),
                            "tail": nudge_err.get("tail", ""),
                            "log": A.project_file(root, "nudge-log", key=A.next_project_key(root))}
            if nudge_err else None,
            "agent_errors": [{"time": hh, "text": text} for hh, text in errs]}
    else:
        facts["workspaces"] = [{"path": ws["path"], "seconds_since_write": int(time.time() - ws["mtime"])}
                               for ws in A.all_workspaces()[:5]]
    facts["returned_reviews"] = [{"id": review["id"], "slice": review.get("slice"), "verdict": review.get("verdict"),
                                  "state": review.get("state")} for review in A.returned_reviews(root)]
    revs = A.reviews(root, cfg["reviews"])
    facts["reviews"] = [{"file": name, "verdict": verdict} for name, verdict in revs]
    facts["rounds"] = {"spent": A.rounds(root, cfg["reviews"]), "budget": S.get(cfg, "round_budget")} \
        if revs else None
    facts["throughput"] = A.throughput(root, cfg, hours=window_hours) if impl else None
    g = A.git_state(root)
    facts["repository"] = {"log": [line for line in g["log"][:3] if line], "dirty_files": len(g["dirty"]),
                           "ahead": int(g["ahead"]) if str(g["ahead"]).isdigit() else None,
                           "behind": g.get("behind"), "base": g.get("base"), "merged": bool(g.get("merged"))}
    waiting = A.mailbox(root, cfg["mailbox"])
    marked = _marked_mail(cfg, shown)
    facts["mail"] = {
        "dir": cfg.get("mailbox", "agent-mail"), "waiting": waiting,
        "urgent": None if marked is None else [{"id": m["id"], "to": m["to"], "title": m["title"]}
                                               for m in marked[0]],
        # Read after the panel's banner recorded its messages as seen, so the panel does not call them
        # unseen (#30). The document recorded nothing: a marked message nobody was shown is in both lists.
        "unseen": [{"id": m["id"], "class": m["class"], "age_seconds": int(m["age"])}
                   for m in A.unseen_messages(root, cfg)]}
    bd = A.board(root)
    facts["board"] = {"counts": {state: len(items) for state, items in bd.items()},
                      "blocked": [{"id": it["id"], "title": it["title"],
                                   "why": it["notes"].get("needs") or it["notes"].get("waiting") or None}
                                  for it in bd["blocked"]]}
    try:
        waivers = A.open_waiver_report(root)
    except Exception as exc:
        waivers = [f"waiver ledger is unreadable: {exc}"]
    if waivers:
        facts["waivers"] = waivers
    lite_catchup = A.lite_catchup_status(root, bd)
    if lite_catchup is not None:
        facts["lite_catchup"] = lite_catchup
    facts["messages"] = [{"time": hh, "role": kind, "text": text}
                         for hh, kind, text in (A.messages(recs, msg_count, adapter) if impl else [])]
    return facts


# The narrowest a panel is laid out to: past its indents, every line it wraps keeps a column to wrap in.
PANEL_MIN_COLUMNS = 20


def render(cfg, msg_count=8, width=None, max_lines=None, window_hours=24.0, shown=True, facts=None):
    """Render the panel from status_facts. When max_lines is given the output never exceeds it:
    the fixed sections are laid out first and the message log — the only elastic
    part — takes whatever is left. A panel taller than the window scrolls, and a
    scrolled panel stacks its own headers on every refresh. With `shown` false the
    urgent messages it names are not recorded as seen, as in the document (status_facts)."""
    facts = status_facts(cfg, msg_count, window_hours, shown=shown) if facts is None else facts
    impl = cfg.get("implementer") or {}
    # A terminal a few columns wide gets the narrowest panel, which wraps there, and a short one no line: textwrap
    # raised on a width it was handed below one, and -1 lines kept all but the last (LEADS-ADAPTERS).
    w = max(PANEL_MIN_COLUMNS, min(width or shutil.get_terminal_size((120, 40)).columns, 130))
    max_lines = None if max_lines is None else max(0, max_lines)
    L = []
    a = L.append
    # What the panel shows of a transcript, a session's record, mail, the board, a file's name or a vendor's output
    # is shown escaped, a wrapped text a line at a time: an agent writes all of them, and an escape sequence among
    # them acted on the terminal of whoever watched, or a line feed wrote a line that read as polyctl's (LEADS-MCP).

    a(f"{C['b']}{C['cyan']}{'═' * w}{C['reset']}")
    a(f"{C['b']}  {A.shown_text(facts['project'].upper())}{C['reset']}{C['dim']}   polyctl   "
      f"{datetime.fromtimestamp(facts['at']):%d %b %H:%M:%S}{C['reset']}")
    a(f"{C['b']}{C['cyan']}{'═' * w}{C['reset']}")
    if project_mode(cfg) == "lite":
        a(f"  {C['yellow']}{C['b']}{ENFORCEMENT_OFF_LITE}{C['reset']} — nothing is enforced (no reviewer probe, no commit hooks)")
    elif unrecorded_lite(cfg):
        a(f"  {C['yellow']}mode is lite in {unrecorded_lite(cfg)} with no person's record, so full mode stays in force: "
          f"polyctl mode lite --by <name>{C['reset']}")
    if facts.get("push_guard"):
        push_tone = C["dim"] if "is the repository's own pre-push hook" in str(facts["push_guard"]) else C["yellow"]
        a(f"  {push_tone}push guard  {A.shown_text(facts['push_guard'])}{C['reset']}")

    # implementer state
    implementer = facts["implementer"]
    if implementer:
        txt, col = {"working": ("● WORKING", C["green"]),
                    "slowing": ("◐ slowing", C["yellow"]),
                    "stopped": ("■ STOPPED", C["red"]),
                    "idle": ("○ IDLE", C["red"])}.get(implementer["state"], ("? unknown", C["dim"]))
        age, desc = implementer["seconds_since_write"], implementer["doing"]
        agestr = f"last write {age // 60}m {age % 60}s ago" if age is not None else "no transcript"
        unresolved = _unresolved_session(age, implementer["session"])
        if unresolved:
            agestr, desc = f"session {unresolved['how']}", unresolved["why"]
        a(f"\n{col}{C['b']}{txt}{C['reset']}  {C['dim']}{A.shown_text(impl.get('adapter','?'))} · "
          f"{A.shown_text(agestr)}{C['reset']}")
        for i, ln in enumerate(textwrap.wrap(desc, w - 6)[:2]):
            a(f"  {C['dim']}↳{C['reset']} {A.shown_text(ln)}" if i == 0 else f"    {A.shown_text(ln)}")
        elsewhere = implementer["working_elsewhere"]
        if elsewhere:
            a(f"  {C['green']}↳ working in {A.shown_text(elsewhere['name'])}{C['reset']}  {C['dim']}"
              f"{A.shown_text(elsewhere['root'])} · last write {elsewhere['seconds_since_write']}s ago there"
              f"{C['reset']}")
    else:
        a(f"\n{C['yellow']}No implementer session found for this workspace.{C['reset']}")
        a(f"   {C['dim']}{A.shown_text(facts['root'])}{C['reset']}")
        if facts["workspaces"]:
            a("\n   Run it from a project, or point at one:")
            for ws in facts["workspaces"]:
                mins = int(ws["seconds_since_write"] / 60)
                age = f"{mins}m ago" if mins < 90 else f"{mins // 60}h ago"
                # A command to copy: the path quoted as one word for the shell, as `polyctl harness seen` quotes a name; a
                # path no quoting holds as one word in every shell is shown, and no command made of it (LEADS-MCP).
                word = A.copyable_word(ws["path"])
                a(f"     {C['b']}polyctl -C {word}{C['reset']}  {C['dim']}{age}{C['reset']}" if word else
                  f"     {A.shown_text(ws['path'])}  {C['dim']}{age}; no command is printed for a path a shell would "
                  f"read as more than a name{C['reset']}")
        else:
            a(f"   {C['dim']}No local agent sessions found at all. See docs/adapters.md.{C['reset']}")

    # telemetry
    tel = facts["telemetry"]
    if tel and (tel["context_percent"] is not None or tel["last_turn_cost"] is not None or tel["machine_quota"]):
        a(f"\n{C['b']}{C['mag']}── QUOTA / CONTEXT {'─' * max(0, w - 20)}{C['reset']}")
        if tel["context_percent"] is not None:
            note = "  ← start a fresh session" if tel["context_percent"] > 85 else ""
            a(f"   context  {_bar(tel['context_percent'])}{C['dim']}{note}{C['reset']}")
        if tel["last_turn_cost"] is not None:
            lu, avg = tel["last_turn_cost"], tel["cost_average"]
            warn = f"  {C['yellow']}⚠ {lu/max(avg,1):.1f}× average{C['reset']}" if lu > 2 * avg else ""
            # The subagents a turn started spent inside its cost, and inside the total.
            delegated = f", {tel['cost_delegated']:.0f} delegated" if tel["cost_delegated"] else ""
            a(f"   cost     last turn {C['b']}{lu:.0f}{C['reset']} {A.shown_text(tel['cost_unit'])} "
              f"({tel['last_turn_tool_calls']} tool calls) · {tel['turns']} turns, total "
              f"{C['b']}{tel['cost_total']:.0f}{C['reset']}{C['dim']} (avg {avg:.0f}{delegated}){C['reset']}{warn}")
        if tel["machine_quota"]:
            # keyflip reports machine-wide provider windows, which are NOT the
            # implementer's own pool — Kiro bills credits, Claude Code bills a
            # 5h window. Labelling it plainly avoids reading someone else's
            # quota as this agent's.
            a(f"   {C['dim']}other tools on this machine (not {A.shown_text(impl.get('adapter','this agent'))}'s "
              f"pool):{C['reset']}")
            for line in tel["machine_quota"]:
                a(f"     {C['dim']}{A.shown_text(line)}{C['reset']}")

    # problems — only rendered when there is one, so an empty panel means healthy
    trouble = facts["problems"]
    if trouble and (trouble["nudge_error"] or trouble["agent_errors"] or trouble["spinning_minutes"]
                    or trouble["nothing_to_do_since"] is not None):
        a(f"\n{C['b']}{C['red']}── PROBLEMS {'─' * max(0, w - 13)}{C['reset']}")
        if trouble["nothing_to_do_since"] is not None:
            a(f"   {C['yellow']}nothing to do{C['reset']} "
              f"{C['dim']}{_idle_answer_text({'since': trouble['nothing_to_do_since']})}{C['reset']}")
        if trouble["spinning_minutes"]:
            a(f"   {C['red']}spinning{C['reset']} {C['dim']}{trouble['spinning_minutes']}m busy, nothing committed "
              f"or changed{C['reset']}")
            a(f"     {C['dim']}activity is not progress — re-specify, split, or check for "
              f"a wait loop{C['reset']}")
        nudge_err = trouble["nudge_error"]
        if nudge_err:
            mins = int((time.time() - nudge_err["at"]) / 60)
            a(f"   {C['red']}restart failed{C['reset']} {C['dim']}{mins}m ago · "
              f"exit {nudge_err['code']}{C['reset']}")
            for ln in textwrap.wrap(nudge_err["tail"], w - 8)[:2]:
                a(f"     {C['dim']}{A.shown_text(ln)}{C['reset']}")
            a(f"     {C['dim']}full log: {_home_relative(nudge_err['log'])}{C['reset']}")
        for error in trouble["agent_errors"]:
            for i, ln in enumerate(textwrap.wrap(error["text"], w - 12)[:2]):
                a(f"   {C['dim']}{error['time']}{C['reset']} {C['yellow']}agent error{C['reset']}  {A.shown_text(ln)}"
                  if i == 0 else f"        {C['dim']}│{C['reset']}  {A.shown_text(ln)}")

    # A returned review is handled before new work starts (#28, W1).
    for review in facts["returned_reviews"]:
        # One that ended with no verdict is collected and submitted again; it was told to be handled as a
        # review that came back (PIPELINE-HANDLE-2). Its record is a file in the tree, so what it says is shown
        # escaped, and its id goes into the command to copy only as an id polyctl makes, quoted as one word for any shell
        # the person may paste it into: a PowerShell window runs `$(...)` inside double quotes (LEADS-MCP).
        rid, slice_ = A.shown_text(review["id"]), A.shown_text(review["slice"] or "a slice")
        made = str(review["id"])
        word = A.copyable_word(made) if made[:2] == "R-" and made[2:].isascii() and made[2:].isdigit() else None
        collect = (f"({C['b']}polyctl review collect {word}{C['reset']})" if word else
                   f"({C['red']}its id is none polyctl makes: read its record in .polyctl/reviews/ before acting on it"
                   f"{C['reset']})")
        a(f"\n   {C['yellow']}{C['b']}REVIEW RETURNED{C['reset']} for {slice_}: "
          f"{rid} {A.shown_text(review['verdict'])} — handle it before new work {collect}" if review["verdict"] else
          f"\n   {C['yellow']}{C['b']}REVIEW ENDED{C['reset']} for {slice_}: "
          f"{rid} {A.shown_text(review['state'])}, no verdict — collect it, then submit again {collect}")
    # reviews + round budget
    if facts["reviews"]:
        rn, budget = facts["rounds"]["spent"], facts["rounds"]["budget"]
        a(f"\n{C['b']}{C['mag']}── REVIEWS {'─' * max(0, w - 12)}{C['reset']}")
        if rn > budget:
            a(f"   {C['red']}⚠ round {rn}/{budget} — over budget: re-specify, split, "
              f"or change actor{C['reset']}")
        elif rn:
            a(f"   {C['dim']}round {rn}/{budget}{C['reset']}")
        for review in facts["reviews"]:
            col = C["green"] if "APPROVED" in review["verdict"].upper() else C["yellow"]
            a(f"   {A.shown_text(review['file'].split('-pr')[0])}   {col}{A.shown_text(review['verdict'])}{C['reset']}")

    # throughput: what the window produced, so busy-and-landing-nothing shows (#91)
    tp = facts["throughput"]
    if tp is not None:
        label = _window_label(window_hours)
        a(f"\n{C['b']}{C['mag']}── THROUGHPUT {label} {'─' * max(0, w - 16 - len(label))}{C['reset']}")
        counts, state = _throughput_lines(tp)
        colour = {"stalled": C["red"], "busy": C["yellow"], "idle": C["dim"],
                  "landing": C["green"]}.get(tp["state"], "")
        a(f"   {C['dim']}{counts}{C['reset']}")
        # A stall names paths and a reason; keep it to two lines so a bounded panel stays bounded.
        for i, ln in enumerate(textwrap.wrap(state, w - 6, break_on_hyphens=False)[:2]):
            a(f"   {colour}{A.shown_text(ln)}{C['reset']}" if i == 0
              else f"     {C['dim']}{A.shown_text(ln)}{C['reset']}")

    # git + mail
    repo = facts["repository"]
    a(f"\n{C['b']}{C['mag']}── REPOSITORY {'─' * max(0, w - 15)}{C['reset']}")
    for ln in repo["log"]:
        a(f"   {A.shown_text(ln[:w-5])}")
    a(f"   {C['dim']}{repo['dirty_files']} files uncommitted · {C['reset']}{_checkout_position(repo)}")

    mail = facts["mail"]
    a(f"\n   {C['b']}Mailbox:{C['reset']} " +
      (", ".join(A.shown_text(name) for name in mail["waiting"]) if mail["waiting"]
       else f"{C['dim']}empty{C['reset']}"))
    if mail["urgent"] is not None:
        for line in _banner_lines(mail["dir"], mail["urgent"], len(mail["waiting"])):
            a(f"   {line}")
    unseen = mail["unseen"]
    if unseen:
        oldest = unseen[0]
        a(f"   {C['yellow']}oldest unseen{C['reset']} {A.shown_text(oldest['id'])}  {C['dim']}{oldest['class']}, "
          f"{oldest['age_seconds'] // 60}m" + (f" · {len(unseen) - 1} more unseen" if len(unseen) > 1 else "")
          + f"{C['reset']}")

    # Board — one line, because a parked item is invisible by construction: work
    # moved on past it, so no other signal in this panel looks wrong.
    board = facts["board"]
    counts = " · ".join(f"{board['counts'][k]} {k}" for k in
                        ("running", "blocked", "queued", "verified", "done") if board["counts"][k])
    # Drawn when it names something: a board holding only the inbox drew a `Board:` naming nothing (LEADS-ADAPTERS).
    if counts:
        a(f"   {C['b']}Board:{C['reset']}   {counts}")
        for it in board["blocked"]:
            why = it["why"] or "reason not recorded"
            for i, ln in enumerate(textwrap.wrap(f"{it['id']}  {it['title']} — {why}", w - 14)[:2]):
                a(f"     {C['red']}⊘{C['reset']} {A.shown_text(ln)}" if i == 0
                  else f"       {C['dim']}{A.shown_text(ln)}{C['reset']}")
    for line in facts.get("waivers") or ():
        a(f"   {C['b']}Waiver:{C['reset']}  {A.shown_text(line)}")
    lite_cu = facts.get("lite_catchup")
    if lite_cu:
        c_map = lite_cu.get("counts") or {}
        summary = " · ".join(f"{c_map.get(k, 0)} {k}" for k in A.LITE_CATCHUP_STATES)
        a(f"   {C['b']}Lite catch-up:{C['reset']} {A.shown_text(summary)}")

    # The message log is elastic and goes last, so a short window drops history
    # rather than the state you actually steer by.
    msgs_block = []
    if facts["messages"]:
        msgs_block.append(f"\n{C['b']}{C['mag']}── RECENT MESSAGES {'─' * max(0, w - 20)}{C['reset']}")
        for message in facts["messages"]:
            tag = f"{C['blue']}YOU  {C['reset']}" if message["role"] == "user" else f"{C['cyan']}AGENT{C['reset']}"
            for i, ln in enumerate(textwrap.wrap(message["text"], w - 14)[:3]):
                msgs_block.append(f"   {C['dim']}{message['time']}{C['reset']} {tag}  {A.shown_text(ln)}" if i == 0
                                  else f"        {C['dim']}│{C['reset']}      {A.shown_text(ln)}")

    if max_lines is None:
        return "\n".join(L + msgs_block)

    # Truncate by real lines, not by list elements: a section header carries its
    # own leading blank line, so element count and line count are not the same.
    fixed = "\n".join(L).split("\n")
    if len(fixed) >= max_lines:
        return "\n".join(fixed[:max_lines])
    room = max_lines - len(fixed)
    msg_lines = "\n".join(msgs_block).split("\n") if msgs_block else []
    if len(msg_lines) > room:
        msg_lines = msg_lines[:max(0, room - 1)]
        if msg_lines:
            msg_lines.append(f"   {C['dim']}… older messages hidden (window too short){C['reset']}")
    return "\n".join(fixed + msg_lines)


def _marked_mail(cfg, shown):
    """(the marked messages for the role running this command, how many messages wait), or None when the
    mailbox cannot be read. Where they are `shown`, drawn for whoever runs the command, they are recorded
    as seen: named on a screen is shown to its reader (#30). A document a program reads shows nobody anything.

    A person, or a caller with no POLYCTL_ROLE, is shown what is marked for either role (#29).
    """
    root = cfg["root"]
    try:
        urgent = A.urgent_messages(root, cfg, A.invoking_role())
        waiting = len(A.mailbox(root, cfg.get("mailbox", "agent-mail")))
        if shown:
            A.mail_seen(root, [m["id"] for m in urgent], A.invoking_role() or "person")
    except OSError:
        return None
    return urgent, waiting


def _banner_lines(mailbox_dir, urgent, waiting):
    """The banner: each marked message and whom it is for, then how many others wait (#29).

    A message's title is its writer's and its id a file's name, so both are shown escaped (LEADS-MCP).
    """
    lines = [f"{C['red']}{C['b']}URGENT{C['reset']} for the {m['to']}: {C['b']}{A.shown_text(m['title'])}"
             f"{C['reset']}  {C['dim']}{A.shown_text(m['id'])}{C['reset']}" for m in urgent]
    others = waiting - len(urgent)
    if others > 0:
        lines.append(f"{C['dim']}{others} other message(s) waiting in {A.shown_text(mailbox_dir)}/{C['reset']}")
    return lines


def _mailbox_banner(cfg, shown=True):
    """Lines naming the marked messages for the role running this command, and how many others wait (#29).

    A person, or a caller with no POLYCTL_ROLE, sees what is marked for either role. With `shown` false
    nothing is recorded (_marked_mail): `polyctl watch --web` shows the lines to whatever fetched the
    page, and a fetch is no proof that the message's reader saw it.
    """
    marked = _marked_mail(cfg, shown)
    return [] if marked is None else _banner_lines(cfg.get("mailbox", "agent-mail"), *marked)


def cmd_status(cfg, args):
    cfg = _coordination_cfg(cfg, args)
    window = getattr(args, "window", None) or 24.0
    if getattr(args, "json", False):
        # The facts alone, as one document: no colour, no banner, nothing else on stdout, and nothing
        # recorded as seen, since no reader was shown the messages it names (JSON-OUTPUT).
        print(json.dumps(status_facts(cfg, args.messages, window, shown=False), ensure_ascii=False))
        return
    print(render(cfg, args.messages, window_hours=window))


def cmd_watch(cfg, args):
    cfg = _coordination_cfg(cfg, args, record=not getattr(args, "web", False))
    if getattr(args, "web", False):
        return _watch_web(cfg, args)
    if getattr(args, "port", None) is not None:
        print("polyctl watch: --port is the port of --web; add --web to serve the pages", file=sys.stderr)
        return 2
    interval = getattr(args, "interval", None)
    if isinstance(interval, bool) or not isinstance(interval, int) or interval < 1:
        print(
            f"polyctl watch: --interval {interval}: refresh interval must be at least 1 second",
            file=sys.stderr,
        )
        return 2
    if not A.terminal():
        # A pipe, a log or a dumb terminal gets the panel once. Looping there wrote the alternate
        # screen and a clear before every frame into whatever read it, and never ended (CLI-ROBUST).
        width = shutil.get_terminal_size((120, 40)).columns
        print("\n".join(render_fleet(width)) if getattr(args, "all", False) else render(cfg, args.messages, width))
        return 0
    sys.stdout.write("\033[?1049h\033[?25l")   # alternate screen, hidden cursor
    try:
        while True:
            size = shutil.get_terminal_size((120, 40))
            if getattr(args, "all", False):
                lines = render_fleet(size.columns)
                out = "\n".join(lines[:max(4, size.lines - 2)])
            else:
                out = render(cfg, args.messages, size.columns, size.lines - 2)
            sys.stdout.write("\033[H\033[J" + out +
                             f"\n{C['dim']}  every {args.interval}s · Ctrl+C to exit{C['reset']}")
            sys.stdout.flush()
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass
    finally:
        sys.stdout.write("\033[?25h\033[?1049l")  # cursor back, restore scrollback
        sys.stdout.flush()


WEB_PORT = 8732           # `polyctl watch --web`, beside `polyctl a2a serve` on 8731
WEB_COLUMNS = 120         # the width a panel is laid out to when it cannot read its terminal's


def _load_config_readonly(root):
    """Read `root`'s config without registering it in ~/.polyctl/projects.json or .polyctl/project-key (WEB-API).

    A test double for `A.load_config` that takes `root` alone (tests/test_json_output.py) has no `record`
    keyword; a TypeError raised inside `load_config` itself is re-raised rather than retried with `record=True`.
    """
    try:
        return A.load_config(root, record=False)
    except TypeError as exc:
        if "unexpected keyword argument 'record'" not in str(exc):
            raise
        return A.load_config(root)


def _web_pages(root, args):
    """The pages `polyctl watch --web` serves (WEB-VIEW, WEB-API): {path: (label, compute)}, each computed when asked for.

    A page is what `polyctl watch`, `polyctl board`, `polyctl next` (the pipeline) and `polyctl fleet` show at that
    moment, by the functions those commands and `/api/*` use. The project's config is read again
    for each request without recording the project in the registry, so a view left open for a day
    shows a session or a role that changed after it started and writes nothing anywhere. One
    difference from the terminal is deliberate: a page marks no urgent message seen (#30), as
    `polyctl status --json` marks none: both read with `shown` false (status_facts). Any process on
    this machine can fetch a loopback page, and a fetch is no proof that a person read it; an
    urgent message stays unseen, and its alarm keeps climbing, until a command shows it to its
    reader.
    """
    from . import web

    def panel():
        cfg = _load_config_readonly(root)
        return render(cfg, args.messages, WEB_COLUMNS, shown=False,
                      facts=status_facts(cfg, args.messages, shown=False))

    def board():
        cfg = _load_config_readonly(root)
        facts = board_facts(cfg, shown=False)
        mail = facts["mail"]
        banner = [] if mail["urgent"] is None else _banner_lines(mail["dir"], mail["urgent"], mail["waiting"])
        return "\n".join(banner + _board_lines(cfg, facts=facts))

    def pipeline():
        return web.render_pipeline(A.pipeline_facts(_load_config_readonly(root)))

    def fleet():
        return "\n".join(render_fleet(WEB_COLUMNS))

    def billing():
        from . import billing as B
        return web.render_billing(B.billing_facts(root))

    return {"/": ("panel", panel), "/board": ("board", board),
            "/pipeline": ("pipeline", pipeline), "/fleet": ("fleet", fleet),
            "/billing": ("billing", billing)}


def _web_api(root, args):
    """The JSON endpoints `polyctl watch --web` serves beside its pages (WEB-API): {path: compute}."""
    from . import billing as B
    return {
        "/api/status": lambda: status_facts(_load_config_readonly(root), args.messages, shown=False),
        "/api/board": lambda: board_facts(_load_config_readonly(root), shown=False),
        "/api/pipeline": lambda: A.pipeline_facts(_load_config_readonly(root)),
        "/api/fleet": lambda: fleet_facts(),
        "/api/billing": lambda: B.billing_facts(root),
    }


def _watch_web(cfg, args):
    """Serve the pages on 127.0.0.1 until Ctrl+C: a browser tab in place of a terminal (WEB-VIEW, WEB-API)."""
    from . import web
    port = WEB_PORT if args.port is None else args.port
    if not 0 <= port <= 65535:
        print(f"polyctl watch --web: --port {port}: a port is 0 to 65535, and 0 takes a free one", file=sys.stderr)
        return 2
    if args.interval < 1:
        # A page refreshed every 0 seconds reloads as fast as the browser can ask.
        print(f"polyctl watch --web: --interval {args.interval}: a page refreshes at most once a second", file=sys.stderr)
        return 2
    root = cfg["root"]
    try:
        server = web.listen(_web_pages(root, args), cfg.get("project") or os.path.basename(root), args.interval, port,
                            api=_web_api(root, args))
    except OSError as exc:
        print(f"polyctl watch --web: cannot listen on 127.0.0.1:{port}: {exc.strerror or exc}", file=sys.stderr)
        return 1
    start = "/fleet" if args.all else "/"
    print(f"polyctl watch --web: http://127.0.0.1:{server.server_port}{start}  read-only, refreshes every "
          f"{args.interval}s · Ctrl+C to stop", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _fleet_rows():
    """One row per workspace with a local agent session, what needs a human first.

    `polyctl fleet` draws the rows and `polyctl fleet --json` prints them, under the keys docs/parallel.md
    lists (JSON-OUTPUT).
    """
    rows = []
    for ws in A.all_workspaces():
        root = ws["path"]
        try:
            cfg = _load_config_readonly(root)
        except Exception:
            continue
        impl = cfg.get("implementer") or {}
        # Read as `polyctl status` reads it there, its project's adapter layer included (LEADS-ADAPTERS).
        adapter = A.load_adapter(impl.get("adapter", ""), root) if impl else {}
        state, age, desc = A.busy(cfg, adapter) if impl else ("unknown", None, "")
        session = _session_facts(A.session_state(cfg, "implementer"))
        bd = A.board(root)
        g = A.git_state(root)
        rows.append({"name": cfg.get("project") or os.path.basename(root), "root": root,
                     "state": state, "seconds_since_write": age, "doing": desc, "session": session,
                     "queued": len(bd["queued"]), "blocked": len(bd["blocked"]),
                     "running": len(bd["running"]), "dirty_files": len(g["dirty"]),
                     "mail_waiting": len(A.mailbox(root, cfg["mailbox"])),
                     "spinning_minutes": A.spinning(root),
                     "has_source": bool(A.sources(root))})
    # what needs a human first: spinning, then blocked, then idle
    rows.sort(key=lambda r: (r["spinning_minutes"] is None, r["blocked"] == 0, r["state"] != "idle"))
    return rows


def fleet_facts():
    """The fleet, read once: when it was read, and the rows in the order `polyctl fleet` draws them (JSON-OUTPUT)."""
    return {"at": int(time.time()), "projects": _fleet_rows()}


def render_fleet(width=None, facts=None):
    w = max(PANEL_MIN_COLUMNS, min(width or shutil.get_terminal_size((120, 40)).columns, 130))
    facts = fleet_facts() if facts is None else facts
    L = [f"{C['b']}{C['cyan']}{'═' * w}{C['reset']}",
         f"{C['b']}  ALL PROJECTS{C['reset']}{C['dim']}   polyctl   "
         f"{datetime.fromtimestamp(facts['at']):%d %b %H:%M:%S}{C['reset']}",
         f"{C['b']}{C['cyan']}{'═' * w}{C['reset']}"]
    rows = facts["projects"]
    if not rows:
        L.append(f"\n{C['dim']}No workspaces with a local agent session.{C['reset']}")
        return L
    for r in rows:
        dot, col = {"working": ("●", C["green"]), "slowing": ("◐", C["yellow"]),
                    "stopped": ("■", C["red"]),
                    "idle": ("○", C["red"])}.get(r["state"], ("?", C["dim"]))
        agestr = f"{r['seconds_since_write'] // 60}m" if r["seconds_since_write"] is not None else "—"
        flags = []
        if r["spinning_minutes"]:
            flags.append(f"{C['red']}spinning {r['spinning_minutes']}m{C['reset']}")
        if r["blocked"]:
            flags.append(f"{C['red']}{r['blocked']} blocked{C['reset']}")
        if r["mail_waiting"]:
            flags.append(f"{C['cyan']}{r['mail_waiting']} mail{C['reset']}")
        if not r["has_source"]:
            flags.append(f"{C['dim']}no source{C['reset']}")
        # A project's name and what its session says it does are its agent's to write: shown escaped (LEADS-MCP).
        L.append(f"\n {col}{dot}{C['reset']} {C['b']}{A.shown_text(r['name'][:22]):<22}{C['reset']}"
                 f"{C['dim']}{r['state']:<8} {agestr:>4}{C['reset']}  "
                 f"q{r['queued']} r{r['running']} "
                 f"{C['dim']}·{C['reset']} {r['dirty_files']} dirty"
                 + ("   " + "  ".join(flags) if flags else ""))
        desc = r["doing"]
        unresolved = _unresolved_session(r["seconds_since_write"], r["session"])
        if unresolved:
            desc = f"session {unresolved['how']}: {unresolved['why']}"          # why it is unknown (SESSION-IDENTITY)
        if desc:
            for ln in textwrap.wrap(desc, w - 8)[:1]:
                L.append(f"     {C['dim']}↳ {A.shown_text(ln)}{C['reset']}")
    return L


def cmd_fleet(cfg, args):
    if getattr(args, "json", False):
        # The rows alone, as one document: no colour, no header, nothing else on stdout (JSON-OUTPUT).
        print(json.dumps(fleet_facts(), ensure_ascii=False))
        return 0
    for ln in render_fleet():
        print(ln)
    return 0


def cmd_tail(cfg, args):
    for line in _mailbox_banner(cfg):
        print(line)
    msgs_path, _ = A.session_paths(cfg)
    if not msgs_path:
        session = A.session_state(cfg, "implementer") or {}
        why = session.get("why") if not session.get("session") else None
        print(f"No implementer session found: {why}" if why else "No implementer session found.", file=sys.stderr)
        return 1
    _, _, adapter = _ctx(cfg)
    for hh, kind, text in A.messages(A.read_tail(msgs_path), args.n, adapter):
        who = "YOU  " if kind == "user" else "AGENT"
        print(f"--- {hh} [{who}] ---\n{_shown_lines(text)}\n")


def _shown_lines(text):
    """Text of many lines - a transcript's words, a message's body - as a person reads it: a line at a time, each
    escaped as A.shown_text escapes one, so its lines stay lines and nothing in them acts on a terminal
    (LEADS-MCP)."""
    return "\n".join(A.shown_text(line) for line in str(text).split("\n"))


def cmd_mail(cfg, args):
    cfg = _coordination_cfg(cfg, args)
    root = cfg["root"]
    d = os.path.join(root, cfg["mailbox"])
    if args.action in ("list", "read"):
        raw_role = (os.environ.get("POLYCTL_ROLE") or "").strip().lower()
        if raw_role and raw_role not in A.ROLES and raw_role != "person":
            print("POLYCTL_ROLE names no mail reader")
            return 1
        filter_to = getattr(args, "mail_to", None)
        target_role = A.normalise_mail_party(filter_to, cfg) if filter_to is not None else None
        # A turn of the implementer or the reviewer reads its own inbox, as polyctl_inbox gives it and as `mail ack`
        # lets it handle; `--to` handed it the bodies of another reader's. The architect, who runs the board, and a
        # person or admin read any (FAB-851).
        if args.action == "read" and raw_role in ("implementer", "reviewer") \
                and target_role not in (None, raw_role, "anyone"):
            print(f"refused: mail to the {target_role} is not the {raw_role}'s to read (POLYCTL_ROLE={raw_role}); "
                  "`polyctl mail read` shows your own, and `polyctl mail list --to "
                  f"{target_role}` what still waits there")
            return 1
        for line in _mailbox_banner(cfg):
            print(line)
        # What a reader's own command lists is seen by that reader, not yet handled (#30, MSG-FIX-1).
        role = A.invoking_role() or ("person" if raw_role == "person" else None)
        reader = role or "person"
        shown = [f for f in A.mailbox(root, cfg["mailbox"]) if A.addressed_to(f, cfg, reader, root=root)]
        if not (reader in ("person", "admin") and A.agent_harness_refusal()):
            A.mail_seen(root, shown, reader)
        if filter_to is not None:
            if target_role is None:
                print(f"unknown mail recipient {filter_to!r}")
                return 2
            visible = [f for f in A.mailbox(root, cfg["mailbox"]) if A.addressed_to(f, cfg, target_role, root=root)]
        elif role is not None:
            visible = shown
        else:
            visible = A.mailbox(root, cfg["mailbox"])
    # A message's name and body are its writer's, an agent's among them: shown escaped (LEADS-MCP).
    if args.action == "list":
        for f in visible:
            meta = A.mail_meta(os.path.join(d, f))
            sender, recipient = meta.get("from"), meta.get("to")
            if not (sender and recipient):
                matched = A.re.match(r"^\d{8}-\d{4}-(.+?)-to-(.+?)-[A-Za-z]+-", f)
                if matched:
                    sender = sender or matched.group(1)
                    recipient = recipient or matched.group(2)
            if sender and recipient:
                print(f"{A.shown_text(f)}  {C['dim']}{A.shown_text(sender)} → {A.shown_text(recipient)}{C['reset']}")
            else:
                print(A.shown_text(f))
    elif args.action == "read":
        for f in visible:
            print(f"===== {A.shown_text(f)} =====\n{_shown_lines(open(os.path.join(d, f), encoding=UTF8).read())}")
    elif args.action == "send":
        os.makedirs(d, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        topic = A.safe_slug((args.topic or "note").lower())
        impl, arch = A.mail_names(cfg)
        raw_role = (os.environ.get("POLYCTL_ROLE") or "").strip().lower()
        if raw_role and raw_role not in A.ROLES and raw_role != "person":
            print("refused: POLYCTL_ROLE names no mail sender")
            return 2
        active_role = raw_role or None
        harness_refusal = A.agent_harness_refusal()
        raw_from = getattr(args, "mail_from", None)
        if raw_from is not None:
            sender_role = A.normalise_mail_party(raw_from, cfg)
            if sender_role is None or sender_role == "anyone":
                print(f"unknown mail sender {raw_from!r}")
                return 2
            if harness_refusal and sender_role in ("person", "admin"):
                print(harness_refusal)
                return 2
            if active_role and sender_role != active_role:
                print(f"refused: POLYCTL_ROLE={active_role} cannot send mail as {sender_role}")
                return 2
            sender = sender_role
        elif active_role:
            if harness_refusal and active_role in ("person", "admin"):
                print(harness_refusal)
                return 2
            sender = active_role
        else:
            sender = arch
        raw_to = getattr(args, "mail_to", None)
        recipient = A.normalise_mail_party(raw_to, cfg) if raw_to is not None else "implementer"
        if recipient is None:
            print(f"unknown mail recipient {raw_to!r}")
            return 2
        body = args.body if args.body is not None else sys.stdin.read()
        if not body.strip() and not getattr(args, "allow_empty", False):
            print("refusing to send an empty message (pass --allow-empty to send one)")
            return 2
        name = f"{stamp}-{sender}-to-{recipient}-{A.safe_slug(args.type.upper(), 'INFO')}-{topic}.md"
        name = A.write_mail(root, cfg, name, (body.rstrip() + "\n") if body.strip() else "",
                     {"kind": args.type.lower(), "from": sender, "to": recipient,
                      "class": getattr(args, "mail_class", None)})
        print(name)
    elif args.action == "ack":
        import fnmatch
        pattern = args.type if args.type and args.type != "INFO" else None
        if not pattern:
            print("usage: polyctl mail ack <file-or-glob>   e.g. polyctl mail ack 'watchdog-to-*-ANOMALY-*'"); return 2
        raw_role = (os.environ.get("POLYCTL_ROLE") or "").strip().lower()
        if raw_role and raw_role not in A.ROLES and raw_role != "person":
            print("not acknowledged: POLYCTL_ROLE names no mail reader")
            return 1
        if not raw_role or raw_role in ("person", "admin"):
            refusal = A.agent_harness_refusal()
            if refusal:
                print(refusal)
                return 2
            reader = raw_role or "person"
        else:
            reader = raw_role
        hits = [f for f in A.mailbox(root, cfg["mailbox"]) if f == pattern or fnmatch.fnmatch(f, pattern)]
        if not hits:
            if not any(ch in pattern for ch in "*?[") and A._already_acknowledged(root, cfg, pattern, reader):
                print(f"already handled: {A.shown_text(pattern)}")
                return 0
            print(f"no message matches {pattern}"); return 1
        if all(A.mail_recipient_role(f, cfg, root=root) == "anyone" and A._handled_by_reader(root, f, reader)
               for f in hits):
            print(f"already handled: {', '.join(A.shown_text(f) for f in hits)}")
            return 0
        # An agent acknowledged another reader's mail, including its append-only handled record. Check the
        # whole glob before consuming any of it; an unknown role is no person's session (LEADS-OPEN).
        refused = [f for f in hits if not A.addressed_to(f, cfg, reader, root=root)]
        if refused:
            print("not acknowledged: these messages belong to another reader, or POLYCTL_ROLE names no mail reader: "
                  + ", ".join(A.shown_text(f) for f in refused))
            print("  ask their reader to acknowledge them with polyctl mail ack; no matching message was consumed")
            return 1
        store = A.mail_store_mode(root) == "append-only"
        if store:
            A.ingest_mail(root, cfg)
        for f in hits:
            if A.mail_recipient_role(f, cfg, root=root) == "anyone":
                if not A.mail_ledger_append(root, {"event": "consumed", "id": f, "by": reader,
                                                   "outcome": args.body or "processed"}):
                    print(f"  {C['red']}not acked{C['reset']} {A.shown_text(f)}: .polyctl/ledger/mail.jsonl cannot be "
                          "written, and that row is the acknowledgement")
                    return 1
            else:
                if store:
                    # Handling is a record; the message stays in the store (#80).
                    A.handle_message(root, cfg, f, reader, args.body or "processed")
                else:
                    os.remove(os.path.join(d, f))
                A.mail_ledger_append(root, {"event": "consumed", "id": f, "by": reader,
                                            "outcome": args.body or "processed"})
            print(f"  {C['green']}acked{C['reset']} {A.shown_text(f)}")
    elif args.action == "sync":
        A.ingest_mail(root, cfg)
        try:
            commit, where = A.sync_mail(root, cfg)
        except (RuntimeError, OSError, subprocess.CalledProcessError) as exc:
            print(f"{C['red']}not synced{C['reset']}: {exc}")
            return 1
        print(f"{C['green']}synced{C['reset']} the message store {commit[:12]} → {where}")
    elif args.action == "compact":
        # The age shares its positional with send's type, so no argparse type can read it; the
        # same parser can (CLI-ROBUST). A bare number is days, as it always was.
        try:
            days = A.time_span(args.type, "d") if args.type and args.type != "INFO" else 30.0
        except ValueError as exc:
            print(f"polyctl mail compact: {exc}")
            return 2
        compacted = A.compact_messages(root, days)
        print(f"compacted {len(compacted)} stored message(s) older than {days:g} day(s) to stubs; "
              "their bodies stay in .polyctl/mail/archive/")
    elif args.action == "log":
        A.reconcile_mail_ledger(root, cfg)
        for r in A.mail_log(root, 40):
            when = datetime.fromtimestamp(r["at"]).strftime("%d %b %H:%M")
            extra = f"  stood {r['stood_s'] // 60}m" if r.get("stood_s") is not None else ""
            print(f"  {when}  {A.shown_text(r.get('event', '?')):<9} {A.shown_text(r.get('id', '')[:70])}{extra}")
    elif args.action == "search":
        if not args.type or args.type == "INFO":
            print("usage: polyctl mail search <text>"); return 2
        for r in A.mail_search(root, args.type):
            when = datetime.fromtimestamp(r["at"]).strftime("%d %b %H:%M")
            print(f"  {when}  {A.shown_text(r.get('kind') or ''):<9} {A.shown_text(r['id'][:60])}  "
                  f"{C['dim']}{A.shown_text(r.get('summary', '')[:70])}{C['reset']}")


# ---- the machine's event log, read and followed (EVENTS-LOG) ------------------------------

EVENTS_FOLLOW_SECONDS = 1.0     # how often `polyctl events --follow` looks for new lines: a stat and a read, then a sleep


def _events_wait(seconds):
    """The pause between two looks at the event log; a test puts its own in."""
    time.sleep(seconds)


def _event_value(value):
    """One value of an event as a person reads it: a plain word as it is, anything else as JSON.

    Any program on the machine can write to the log, so a string with a space is quoted, and one
    holding a character a terminal would act on - an escape, a direction override - is escaped.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str) and value.isprintable():
        return value if value and not any(ch.isspace() for ch in value) else json.dumps(value, ensure_ascii=False)
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), default=str)


def _event_text(row):
    """One event as a line a person reads: its local time, project and kind, then name=value for what it carried.

    A line another program wrote in its own shape is shown too: what it holds beside the time,
    the project and the kind is read as if it were the payload.
    """
    at, when = row.get("at"), "????-??-?? ??:??:??"
    if isinstance(at, (int, float)) and not isinstance(at, bool):
        try:
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(at))
        except (ValueError, OverflowError, OSError):
            pass
    fields = dict(row["data"]) if isinstance(row.get("data"), dict) else {}
    fields.update((key, value) for key, value in row.items()
                  if key not in ("at", "project", "kind") and not (key == "data" and isinstance(value, dict)))
    carried = " ".join(f"{_event_value(key)}={_event_value(value)}" for key, value in fields.items()
                       if value is not None)
    return (f"{C['dim']}{when}{C['reset']}  {_event_value(row.get('project', '?')):<14} "
            f"{C['cyan']}{_event_value(row.get('kind', '?')):<17}{C['reset']} {carried}").rstrip()


def cmd_events(cfg, args):
    """What polyctl did on this machine, read from its event log (EVENTS-LOG).

    The newest events of every project, or of one, or every one since a time; with --follow, then
    each event as it is written, until Ctrl+C. Following looks at the file once a second - a stat
    and a read of what is new, never a busy loop - and goes on across the bound's trims
    (A.EventTail). --json prints each event as a line of JSON in the log's own shape - polyctl's lines as
    they were written - for a program to read; what is said about the log itself then goes to
    standard error, so the output stays one event a line.
    """
    tail = A.EventTail()
    since = args.since.moment() if args.since else None

    def wanted(rows):
        return [row for row in rows if A.event_matches(row, args.project, since)]

    def say(text):
        if args.json:
            print(text, file=sys.stderr, flush=True)
        else:
            print(f"{C['dim']}{text}{C['reset']}", flush=True)

    def show(rows):
        # Flushed a line at a time: a program reading a pipe gets each event as it is written.
        for row in rows:
            print(A.event_line(row).decode(UTF8).rstrip("\n") if args.json else _event_text(row), flush=True)

    rows = wanted(tail.poll())
    shown = rows[-args.n:] if args.n > 0 else rows
    if len(shown) < len(rows):
        say(f"{len(rows) - len(shown)} earlier event(s) not shown; -n 0 shows every one")
    show(shown)
    skipped = tail.skipped
    if skipped:
        say(f"{skipped} line(s) of {tail.path} hold no event and were passed over")
    if not args.follow:
        if not rows:
            say(f"no events{' of ' + args.project if args.project else ''}"
                f"{' since ' + str(args.since) if args.since else ''} in {tail.path}")
        return 0
    say(f"following {tail.path}; Ctrl+C ends it")
    trouble = None
    try:
        while True:
            _events_wait(EVENTS_FOLLOW_SECONDS)
            try:
                rows = tail.poll()
            except OSError as exc:
                # Said once, not every second; the follower goes on looking until the file can be read.
                if str(exc) != trouble:
                    trouble = str(exc)
                    say(f"cannot read {tail.path}: {exc}; still looking")
                continue
            trouble = None
            if tail.missed:
                tail.missed = False
                say(f"{tail.path} was cut past where this reader had read; events may be missing")
            if tail.skipped > skipped:
                say(f"{tail.skipped - skipped} line(s) hold no event and were passed over")
                skipped = tail.skipped
            show(wanted(rows))
    except KeyboardInterrupt:
        return 0                                        # Ctrl+C is how a follow ends, as it ends `polyctl watch`
