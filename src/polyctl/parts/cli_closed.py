"""A closed reviewer: `polyctl reviewer`, and what a review reads of it as its chain is walked (REVIEWER-CLOSED).

A part of src/polyctl/cli.py, run in its namespace by `_part` as the parts moved out of it are (#44); it is
not importable on its own.

A route that cannot review hands over to the next one by itself. Where a person had decided to leave that next reviewer
alone - its quota is kept for something else, or is spent - nothing said so to polyctl, and the review went to it all the same,
noted only as a fallback. A reviewer closed here stops the review that reaches it: its command is not started, and
none after it is tried. The mark is kept in this project's file in ~/.polyctl, never in the reviewer's block, so the
configuration a person accepted stays the one accepted and nothing new waits for `polyctl harness seen`.
"""


CLOSED_WHY_CHARS = 200              # the longest reason kept: a review prints it in one line


class _ClosedUnreadable(Exception):
    """The marks, or one of them, are there and cannot be read: what they close is not known, so it counts as closed."""


def _closed_root(root):
    """The checkout whose marks a review started at `root` reads: a linked worktree's main one, whose reviewers it runs,
    `polyctl prove`'s throwaway worktree among them."""
    return A.linked_worktree_main(root, throwaway=True) or root


def _closed_marks(root):
    """{reviewer: its mark} as this project's file holds them, {} where there is none; _ClosedUnreadable where there is
    one that cannot be read. A folder with no .polyctl/ shares a key with whatever project bears its name, and has none."""
    import stat
    root = _closed_root(root)
    if not os.path.isdir(os.path.join(root, ".polyctl")):
        return {}
    path = A.project_file(root, "closed-reviewers")
    try:
        # Asked before it is opened: a pipe in its place would hold the review until something wrote to it.
        if not stat.S_ISREG(os.stat(path).st_mode):
            raise _ClosedUnreadable(f"{path} is not a regular file")
        with open(path, encoding=UTF8) as fh:
            held = json.load(fh)
    except FileNotFoundError:
        if os.path.islink(path):
            raise _ClosedUnreadable(f"{path} is a link that leads nowhere") from None
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        raise _ClosedUnreadable(f"{path}: {' '.join(str(exc).split())[:160]}") from None
    marks = held.get("closed") if isinstance(held, dict) else None
    if not isinstance(marks, dict):
        raise _ClosedUnreadable(f"{path} holds no table of closed reviewers")
    return marks


def _closed_opens(mark):
    """When a mark ends, as a datetime with its offset, or None for one without an end; _ClosedUnreadable for one whose
    end cannot be read. The day and the moment it ends are both kept, and must be of one day."""
    from datetime import date, timedelta
    if not isinstance(mark, dict):
        raise _ClosedUnreadable("the mark is not a table")
    if not isinstance(mark.get("why"), str) or not mark["why"].strip():
        raise _ClosedUnreadable("the mark holds no reason")
    if mark.get("until") is None and mark.get("opens") is None:
        return None
    try:
        until, opens = date.fromisoformat(mark["until"]), datetime.fromisoformat(mark["opens"])
        whole = opens.utcoffset() is not None and opens.date() == until + timedelta(days=1)
        opens.timestamp()
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        whole = False
    if not whole:
        raise _ClosedUnreadable("the mark's end date cannot be read")
    return opens


def _closed_when(opens):
    """A moment as a person reads it, its offset beside it: `2026-12-19 00:00 +03:00`."""
    text = opens.isoformat(sep=" ", timespec="minutes")
    return text[:16] + " " + text[16:]


def _mark_reason(name, mark, now=None):
    """Why this mark closes its reviewer now, in one line, or None once its end date has passed."""
    try:
        opens = _closed_opens(mark)
    except _ClosedUnreadable as exc:
        return f"counted as closed, since {exc}; a person opens it with {_open_command(name)}"
    if opens is None:
        return f"closed until a person opens it: {A.shown_text(mark['why'])}"
    if (time.time() if now is None else now) >= opens.timestamp():
        return None
    return (f"closed through {mark['until']}, opening by itself at {_closed_when(opens)}: "
            f"{A.shown_text(mark['why'])}")


def _open_command(name=None):
    """The command a person opens one reviewer with, or every one; a name no shell reads as one word is left to them."""
    return f"polyctl reviewer open {'--all' if name is None else A.copyable_word(name) or '<reviewer>'} --by <name>"


def _closed_reason(root, name, now=None):
    """Why the reviewer `name` is closed now, or None: read from the disk each time it is asked, so a mark written while a
    review runs holds the reviewers it has not come to yet. Marks that cannot be read close every reviewer."""
    try:
        marks = _closed_marks(root)
    except _ClosedUnreadable as exc:
        return f"counted as closed, since the marks cannot be read ({exc}); a person opens every one with {_open_command()}"
    return _mark_reason(name, marks[name], now) if name in marks else None


def _reviewer_name(route, strict=False):
    """The name a review gives a route: its id, or the program it runs; a strict route's binding."""
    route = route if isinstance(route, dict) else {}
    if strict:
        identity = route.get("identity") if isinstance(route.get("identity"), dict) else {}
        return str(identity.get("binding") or route.get("binding") or "reviewer")
    argv = route.get("argv") if isinstance(route.get("argv"), list) else []
    return str(route.get("id") or (argv[0] if argv else "") or "reviewer")


def _left_out(routes, chain):
    """[(position, route)] of the configured routes a chain leaves out, each at the position in it that it stands before.

    A walk reads their marks too. A route left out for its family - and a statement of who wrote the candidate, which any
    agent may make, can put it there - would otherwise be passed over when closed, as if a person had opened it.
    """
    out, position = [], 0
    for route in routes:
        if any(route is each for each in chain):
            position += 1
        else:
            out.append((position, route))
    return out


def _in_order(chain, left_out):
    """The configured routes in their order again, from a chain and what _left_out placed between its routes."""
    return [route for position in range(len(chain) + 1)
            for route in [out for at, out in left_out if at == position] + chain[position:position + 1]]


def _stops_at_closed(root, route, chain, position, strict, failures, labels):
    """{name, reason} of the route the walk has come to, at `position` of its chain or left out just before it, when it is
    closed, and None when it is not: said with why the ones before it gave no review. Nothing of it is started, its
    version is not asked, and no quota is rotated for it."""
    name = _reviewer_name(route, strict)
    reason = _closed_reason(root, name)
    if reason is None:
        return None
    print(f"{C['yellow']}{A.shown_text(name)} is not called{C['reset']}: {reason}")
    for earlier in range(position):
        if earlier in failures:
            print(f"  before it, {A.shown_text(labels.get(earlier, 'reviewer'))} gave no review: "
                  f"{A.shown_text(failures[earlier].get('reason') or 'no reason was given')}")
    after = [A.shown_text(_reviewer_name(later, strict)) for later in chain[position:] if later is not route]
    print(f"  {C['dim']}it stops here" + (f": {', '.join(after)} after it is not tried either" if after else "")
          + f"; `polyctl reviewer` shows which reviewers are closed{C['reset']}")
    return {"name": name, "reason": reason}


def _closed_stop(invocation):
    """(name, why) of the closed reviewer a walk stopped at, or None."""
    closed = invocation.get("closed")
    return (closed["name"], closed["reason"]) if closed else None


def _closed_reviewer_lines(cfg):
    """`polyctl doctor`'s line for each reviewer closed now, wherever it stands in the chain; [] when none is."""
    try:
        marks = _closed_marks(cfg["root"])
    except _ClosedUnreadable:
        marks = {name: None for name in _reviewer_names(cfg)}
    lines = [(name, _closed_reason(cfg["root"], name)) for name in marks]
    return [f"{'closed':<16}{C['yellow']}{A.shown_text(name)}{C['reset']}: {reason}" for name, reason in lines if reason]


def _closed_programs(cfg):
    """The programs of this project's closed reviewers, by name."""
    return {os.path.basename(str(route["argv"][0])) for route in A.reviewer_routes(cfg)
            if isinstance(route.get("argv"), list) and route["argv"] and _closed_reason(cfg["root"], _reviewer_name(route))}


def _reviewer_names(cfg):
    """Each reviewer a review of this project can come to, by the name it is closed under: the chain in its order, then
    the actors `polyctl role set reviewer` composed, which `--reviewer` may put in its place."""
    strict = M.is_strict(cfg)
    routes = A.reviewer_routes(cfg)
    if not strict:
        routes = routes + [block for block in A.role_table(cfg)[0].values() if block.get("composed")]
    return list(dict.fromkeys(_reviewer_name(route, strict) for route in routes if route))


def _closed_until(text):
    """(the day, when the reviewer opens) for `--until YYYY-MM-DD`: that whole day is closed, as this machine's clock
    counts it, and the moment is fixed here with its offset, so a clock moved to another zone does not move it.
    ValueError for anything else, a day that has passed among them."""
    from datetime import date, timedelta
    if not A.re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        raise ValueError(f"--until {text!r} is not a day written YYYY-MM-DD, such as 2027-01-31")
    try:
        day = date.fromisoformat(text)
        midnight = datetime.combine(day + timedelta(days=1), datetime.min.time())
        # Where the clocks skip that midnight, Python 3.9 reads it as an hour before, still on the closed day: the first
        # quarter of an hour that is on the next day is when it ends.
        opens = next(at for at in ((midnight + timedelta(minutes=15 * step)).astimezone() for step in range(97))
                     if at.date() > day)
    except (ValueError, OverflowError, OSError, StopIteration):
        raise ValueError(f"--until {text} is no day this machine's calendar has") from None
    if opens.timestamp() <= time.time():
        raise ValueError(f"--until {text} has passed: the reviewer would be open")
    return text, opens


def _write_closed(root, change):
    """Rewrite the marks as `change(marks)` returns them, under their lock, and return what it was handed; what `change`
    raises leaves them as they were. A mark whose end has passed is dropped as they are written."""
    from .storage import _exclusive_lock, replace_file_durably
    path = A.project_file(root, "closed-reviewers")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with _exclusive_lock(A.project_file(root, "closed-reviewers-lock")):
        kept = change(lambda: _closed_marks(root))
        kept = {name: mark for name, mark in kept.items() if _mark_reason(name, mark)}
        replace_file_durably(path, (json.dumps({"closed": kept}, indent=1, sort_keys=True) + "\n").encode(UTF8))


def cmd_reviewer(cfg, args):
    """Show which reviewers are closed, close one, or open one again (REVIEWER-CLOSED).

    Closing only makes reviews stricter - fewer reviewers are asked, and one that stops grants nothing - so anyone may, as
    anyone may place a hold, and who did is recorded. It never shortens a mark that stands. Opening takes a stop away, so
    it is a person's act, as `polyctl features off` is: --by names a person, never an agent or a role, a shell an agent harness
    runs is refused, and no grant polyctl checks admits it.
    """
    action, name = args.action or "status", args.name
    root = _closed_root(cfg["root"])
    if action == "status":
        if name or args.why or args.until or args.by or args.all:
            print("polyctl reviewer shows every reviewer and takes no name or option; close and open do")
            return 2
        return _reviewer_status(cfg, root)
    if not os.path.isdir(os.path.join(root, ".polyctl")):
        print(f"no polyctl project at {root}: a reviewer is closed for a project")
        return 2
    by = (args.by or "").strip()
    if by and (not by.isprintable() or len(by) > 80):
        print("--by is a name, in one line of at most 80 characters")
        return 2
    return (_close_reviewer if action == "close" else _open_reviewer)(cfg, args, root, name, by)


def _reviewer_status(cfg, root):
    """Each reviewer of the project and whether it is closed, then a mark that names none of them."""
    names = _reviewer_names(cfg)
    try:
        marks = _closed_marks(root)
    except _ClosedUnreadable:
        marks = {}
    if not names and not marks:
        print(f"{C['dim']}No reviewer is configured{_waiting_reviewer(cfg)}.{C['reset']}")
        return 0
    for name in names + sorted(set(marks) - set(names)):
        reason = _closed_reason(root, name)
        if reason is None and name not in names:
            continue
        print(f"  {A.shown_text(name):<28} " + (f"{C['yellow']}{reason}{C['reset']}" if reason
                                                else f"{C['green']}open{C['reset']}")
              + ("" if name in names else f"  {C['dim']}(no reviewer of this project has this name now){C['reset']}"))
        mark = marks.get(name)
        if reason and isinstance(mark, dict) and mark.get("by"):
            print(f"  {'':<28} {C['dim']}by {A.shown_text(_person_line(mark))}{C['reset']}")
    return 0


def _close_reviewer(cfg, args, root, name, by):
    """Close one reviewer of this project, or keep it closed longer."""
    why = " ".join((args.why or "").split())
    if args.all or not name:
        print("name the one reviewer to close; `polyctl reviewer` lists them")
        return 2
    if not why or not why.isprintable() or len(why) > CLOSED_WHY_CHARS:
        print(f"--why is required: the reason a stopped review prints, in one line of at most {CLOSED_WHY_CHARS} characters")
        return 2
    names = _reviewer_names(cfg)
    if name not in names:
        # A mark under a name no review comes to would close nothing, and read as if it did.
        print(f"{C['red']}not closed{C['reset']}: no reviewer of this project is named {A.shown_text(name)}; it has "
              f"{', '.join(map(A.shown_text, names)) or 'none'}")
        return 2
    try:
        until, opens = _closed_until(args.until) if args.until is not None else (None, None)
    except ValueError as exc:
        print(f"{C['red']}not closed{C['reset']}: {exc}")
        return 2
    user, interactive = A._login_and_terminal()
    mark = {"why": A.scan_evidence(why)[0], "until": until, "opens": opens.isoformat() if opens else None,
            "at": int(time.time()), "by": by or A.invoking_role() or user or "unknown", "user": user,
            "interactive": interactive}

    def closed(read):
        marks = read()
        standing = _mark_reason(name, marks[name]) if name in marks else None
        if standing:
            try:
                ends = _closed_opens(marks[name])
            except _ClosedUnreadable:
                ends = None                                 # it may have had no end, so nothing shorter replaces it
            if ends is None or (opens is not None and opens <= ends):
                raise ValueError(f"{A.shown_text(name)} is {standing}. Closing it again can only make "
                                 f"that longer; to change it, a person first runs {_open_command(name)}")
        return dict(marks, **{name: mark})

    code = _change_closed(root, closed, "not closed")
    if code:
        return code
    print(f"{C['yellow']}{C['b']}closed{C['reset']} {A.shown_text(name)}: {_mark_reason(name, mark)}")
    print(f"{C['dim']}A review that comes to it stops there with no verdict (exit 3). One already at work is not stopped: "
          f"`polyctl reviews` shows it, and `polyctl review cancel` stops it.{C['reset']}")
    A.record_notice(root, "reviewer closed", f"{A.shown_text(name)}: {_mark_reason(name, mark)} ({_person_line(mark)})",
                    sent=False, key="reviewer-closed")
    return 0


def _open_reviewer(cfg, args, root, name, by):
    """A person opens one closed reviewer, or with --all every one, marks that cannot be read among them."""
    refusal = A.agent_harness_refusal()
    if refusal:
        print(refusal)
        return 2
    if args.why or args.until:
        print("--why and --until belong to polyctl reviewer close")
        return 2
    if bool(name) == bool(args.all):
        print("name the reviewer to open, or --all for every one; `polyctl reviewer` shows which are closed")
        return 2
    if not by:
        print("--by is required: the person who opens the reviewer")
        return 2
    if by.lower() in _agent_names(cfg) or A.invoking_role():
        print(f"--by names an agent or a role ({A.shown_text(by)}), or an agent's turn runs this; opening a closed reviewer "
              "is a person's act")
        return 2

    def opened(read):
        if args.all:
            return {}
        marks = read()
        if name not in marks or not _mark_reason(name, marks[name]):
            raise ValueError(f"{A.shown_text(name)} is not closed")
        return {other: mark for other, mark in marks.items() if other != name}

    code = _change_closed(root, opened, "not opened")
    if code:
        return code
    user, interactive = A._login_and_terminal()
    what = "every reviewer" if args.all else A.shown_text(name)
    who = _person_line({"by": by, "user": user, "interactive": interactive})
    print(f"{C['green']}open{C['reset']}: {what}, by {A.shown_text(who)}")
    A.record_notice(root, "reviewer opened", f"{what} ({A.shown_text(who)})", sent=False, key="reviewer-opened")
    return 0


def _change_closed(root, change, undone):
    """Write a change to the marks; the exit code, with what stopped it said."""
    from .storage import ReplacedNotDurable
    try:
        _write_closed(root, change)
    except ReplacedNotDurable as exc:
        print(f"{C['yellow']}written, and not known to be on the disk yet{C['reset']}: {exc}")
    except _ClosedUnreadable as exc:
        print(f"{C['red']}{undone}{C['reset']}: the marks cannot be read ({exc}), so every reviewer counts as closed; "
              f"a person opens every one with {_open_command()}")
        return 1
    except (OSError, ValueError) as exc:
        print(f"{C['red']}{undone}{C['reset']}: {exc}")
        return 1
    return 0
