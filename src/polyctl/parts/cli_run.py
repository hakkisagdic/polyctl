"""`polyctl run`: one job handed to the implementer, in one command with one answer (RUN-COMMAND).

A part of src/polyctl/cli.py, run in its namespace by `_part` as the parts split out of it are; it is
not importable on its own.

Work reached the implementer in steps meant for a person: `polyctl board add`, `polyctl slice start`, then a wait for
the watchdog to find the session idle. A program that has found a job - a planner, a night shift, a script -
had no command to hand it over with and no answer to read. `polyctl run` is that command. It starts the turn the
watchdog's nudge starts, through the same code, guards and record, and it gives no authority: a new job
enters the board with its acceptance boundary or not at all, whoever writes it does not verify it, the
commit hook asks what it always asked, and nothing is pushed.
"""

# What `polyctl run` exits with. 3 is a review's "nobody could, and that is no verdict": nothing started, ask again.
RUN_OK, RUN_FAILED, RUN_REFUSED, RUN_LATER = 0, 1, 2, 3
RUN_SCHEMA = "polyctl-run/1"
RUN_TITLE = 100            # a job's first line names it on the board, cut to this many characters
RUN_LOCK_SECONDS = 30      # a cycle holds its lock while a turn's first seconds pass; a run waits that out


class _RunStopped(Exception):
    """A run that ends before, or without, a turn: its exit, its outcome and why."""

    def __init__(self, code, why, outcome=None):
        super().__init__(why)
        self.code, self.why = code, why
        self.outcome = outcome or {RUN_LATER: "not-now", RUN_REFUSED: "refused"}.get(code, "failed")


def _wait_minutes(text):
    """The argparse type= of --wait: minutes, 0 or more."""
    try:
        minutes = float(text)
    except ValueError:
        minutes = -1.0
    if not 0 <= minutes < 1e6:
        raise argparse.ArgumentTypeError(f"{text!r} is no number of minutes, 0 or more")
    return minutes


def cmd_run(cfg, args):
    """Start one implementer turn on one slice, wait for it, and say how it ended.

    Exit 0: the turn ran and ended cleanly, or was left running after `--wait`; the slice's state says whether the job
    is finished, since one turn may not finish it. 1: the turn failed. 2: refused, and asking again changes
    nothing until someone changes what the reason names. 3: not now - a turn at work, a hold, a spent
    window - and nothing was started: ask again later. With `--json` standard output holds one JSON document
    whatever happened, and all else goes to standard error.
    """
    import contextlib
    result = {"schema": RUN_SCHEMA, "outcome": None, "exit": None, "reason": None, "slice": None, "state": None,
              "turn": None, "commits": []}
    code = RUN_FAILED
    try:
        with contextlib.redirect_stdout(sys.stderr) if args.json else contextlib.nullcontext():
            code = _run_job(cfg, args, result)
    except _RunStopped as stop:
        code = stop.code
        result.update(outcome=stop.outcome, reason=stop.why)
    except (LedgerLockTimeout, TableUnreadable, A.BoardChanged) as exc:
        # Each is another process at work or a table that did not answer: what was asked may be asked again.
        code = RUN_LATER
        result.update(outcome="not-now", reason=" ".join(str(exc).split()) or type(exc).__name__)
    except KeyboardInterrupt:
        if not result["turn"]:
            raise
        code = 130
        result.update(outcome="running", reason="interrupted; the turn goes on in a session of its own - "
                                                "`polyctl hold` stops it")
    result["exit"] = code
    if result["slice"]:
        places = _slice_places(A.board(cfg["root"]), result["slice"])
        result["state"] = places[0][0] if places else None
    if args.json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    else:
        _run_shown(result)
    return code


def _run_shown(result):
    """The result as a person reads it: how the turn ended, where the slice stands, what to do next."""
    shown, outcome = A.shown_text, result["outcome"]
    colour = {RUN_OK: C["green"], RUN_LATER: C["yellow"]}.get(result["exit"], C["red"])
    head = [outcome] + [shown(part) for part in (result["slice"], result["state"]) if part]
    print(f"{colour}{'  '.join(head)}{C['reset']}")
    if result["reason"]:
        print(f"  {shown(result['reason'])}")
    turn = result["turn"] or {}
    if turn.get("log"):
        print(f"  {C['dim']}{_slice_age(turn['seconds']) if turn['seconds'] >= 60 else str(turn['seconds']) + 's'} · {len(result['commits'])} commit(s)"
              f"{' ' + ' '.join(sha[:10] for sha in result['commits'][:5]) if result['commits'] else ''} · "
              f"{turn['log']}{C['reset']}")
    if outcome == "ended" and result["state"] == "running":
        print(f"  {C['dim']}the slice is not finished: the watchdog goes on with it where it reads this session, or "
              f"`polyctl run --slice {shown(result['slice'])}` does{C['reset']}")


def _run_job(cfg, args, result):
    """Check, admit, start and wait out one turn; the exit code. `result` is filled as far as it got."""
    from . import watchdog as W
    from .storage import _exclusive_lock
    root = cfg["root"]
    role = A.invoking_role()
    if role in ("implementer", "reviewer"):
        raise _RunStopped(RUN_REFUSED, f"a turn polyctl started for the {role} hands out no work: what is worked on is the "
                                       "architect's or a person's to choose (docs/roles.md)")
    if not cfg.get("implementer"):
        raise _RunStopped(RUN_REFUSED, "this project names no implementer: `polyctl init` writes one")
    job = _run_text(args)
    os.makedirs(W.STATE_DIR, exist_ok=True)
    # The watchdog's own lock: a cycle and a run that both found the tree free would start two turns in it.
    lock = os.path.join(W.STATE_DIR, W.CYCLE_LOCK.format(key=A.project_key(root)))
    with _exclusive_lock(lock, timeout=RUN_LOCK_SECONDS):
        started, before = _run_start(cfg, args, job, result, W)
    if started is None:
        return RUN_OK                                         # nothing to start, or a dry run
    return _run_wait(cfg, args, started, before, result, W)


def _run_text(args):
    """The job's text, from the argument or standard input; "" for none."""
    text = args.prompt or ""
    if text == "-":
        text = sys.stdin.read()
    if "\0" in text:
        raise _RunStopped(RUN_REFUSED, "the job holds a NUL character, which no command line carries")
    return text.strip()


def _run_slice(cfg, args, job, board, named=None):
    """(id, state, item) of the slice this run is for; state None for one the board is to admit.

    With --acceptance and no --slice the id is made from the job and its boundary, so the same job handed over twice
    is one slice and not two. `named` stands in for --slice.
    """
    import hashlib
    import re
    acceptance = " ".join((args.acceptance or "").split())
    if args.acceptance is not None and not acceptance:
        raise _RunStopped(RUN_REFUSED, "--acceptance is empty: say what the work must meet")
    iid = (named or args.slice or "").strip()
    if not iid and acceptance:
        if not job:
            raise _RunStopped(RUN_REFUSED, "a new job needs its words: polyctl run --acceptance \"…\" \"<job>\"")
        iid = "RUN-" + hashlib.sha256(f"{' '.join(job.split())}\0{acceptance}".encode(UTF8, "replace")).hexdigest()[:8]
    if not iid:
        iid, problem = _slice_named(board, None)
        if problem:
            raise _RunStopped(RUN_REFUSED, f"{problem}, or give a new job its acceptance boundary with --acceptance")
    if not re.fullmatch(BOARD_ID, iid):
        raise _RunStopped(RUN_REFUSED, f"`{iid}` cannot be a board id")
    if not _slice_places(board, iid):
        if not acceptance:
            raise _RunStopped(RUN_REFUSED, f"{iid} is not on the board, and an item enters it only with a written "
                                           "acceptance boundary: --acceptance \"what the work must meet\"")
        if not job:
            raise _RunStopped(RUN_REFUSED, f"{iid} is new, and a new job needs its words")
        if "·" in acceptance:
            raise _RunStopped(RUN_REFUSED, "a boundary holds no '·': it separates a board line's notes")
        return iid, None, None
    state, item, problem = _slice_item(board, iid)
    if problem:
        raise _RunStopped(RUN_REFUSED, problem)
    if acceptance and acceptance != " ".join(str(item["notes"].get("acceptance") or "").split()):
        raise _RunStopped(RUN_REFUSED, f"{iid} is on the board with another acceptance boundary: a boundary that changes is "
                                       "a re-specification, the architect's or a person's to record")
    return iid, state, item


def _run_ready(cfg, iid, state, item, board, W):
    """Stop where the board says this slice is not the implementer's to work on now."""
    root = cfg["root"]
    if state is not None and not W.implementers_item(item, cfg):
        raise _RunStopped(RUN_REFUSED, f"{iid} is the {item['notes'].get('role')}'s, not the implementer's")
    if state == "blocked":
        if W.parked_on_quota(item):
            raise _RunStopped(RUN_LATER, f"{iid} is parked on {item['notes'].get('needs')}; the watchdog gives it back")
        raise _RunStopped(RUN_REFUSED, f"{iid} is blocked ({item['notes'].get('needs') or 'no reason written'}): "
                                       f"`polyctl slice start {iid}` lifts a block, the architect's or a person's to lift")
    if state == "queued":
        why = A.lane_not_ready(root, iid)
        if why:
            raise _RunStopped(RUN_REFUSED, f"{why}; a run starts only a READY item")
    elif state not in (None, "running"):
        raise _RunStopped(RUN_REFUSED, f"{iid} is {state}, and a run starts a new item, a READY one or the running one")
    other = [row["id"] for row in board["running"] if row["id"] != iid and W.implementers_item(row, cfg)]
    if other:
        raise _RunStopped(RUN_LATER, f"{', '.join(other)} is running, and the implementer works on one slice at a time")


def _run_done(iid, state, result):
    """Whether the slice is done, and then the answer that says so."""
    if state != "done":
        return False
    result.update(outcome="already-done", reason=f"{iid} is done; nothing started")
    return True


def _run_start(cfg, args, job, result, W):
    """Under the cycle's lock: every check, then the board, then the turn. (started, HEAD before it), or (None, None)."""
    root = cfg["root"]
    board = A.board(root)
    iid, state, item = _run_slice(cfg, args, job, board)
    result["slice"] = iid
    if _run_done(iid, state, result):
        return None, None
    _run_ready(cfg, iid, state, item, board, W)
    adapter, st = A.implementer_adapter(cfg), W.load_state(root)
    stopped = W.turn_stopped_now(root, cfg, adapter, st, S.get(cfg, "watchdog.idle_minutes") * 60,
                                 running=state == "running")
    if stopped:
        raise _RunStopped(RUN_LATER if stopped[0] == "later" else RUN_REFUSED, stopped[1])
    prompt = language.text(cfg, "prompt.run", slice=iid, job=job).strip()
    editing = A.foreign_edits(root, cfg)
    if editing:
        prompt += language.text(cfg, "prompt.nudge-editing", paths=", ".join(editing[:8]))
    turn, stopped = W.implementer_turn(root, cfg, prompt, model=args.model, effort=args.effort, fresh=True,
                                       off_argv=True)
    if stopped:
        code, why = stopped
        raise _RunStopped(RUN_REFUSED, f"{why[0]} is not on PATH" if code == "binary" else why)
    refused = W.implementer_turn_refusal(root, cfg, turn)
    if refused:
        raise _RunStopped(RUN_REFUSED, refused)
    shown = {"adapter": cfg["implementer"].get("adapter"), "model": turn["model"], "effort": turn["effort"],
             "session": "new" if turn["first"] else "resumed"}
    if args.dry_run:
        result["turn"] = shown
        result.update(outcome="would-start", reason=f"{'admits' if state is None else 'starts' if state == 'queued' else 'continues'}"
                                                    f" {iid}; nothing was started, admitted or moved")
        return None, None
    headroom = A.rotate_if_exhausted(cfg, turn["argv"], "implementer")
    if not headroom["ok"]:
        raise _RunStopped(RUN_LATER, headroom["text"])
    # The rotation can wait minutes on keyflip: what the harness runs and what the board says are read again after it,
    # as a nudge reads them (HARNESS-CONFIG, TURN-ARGV).
    unseen = W.harness_config_hold(root) or W.turn_hold(root, cfg, "implementer")
    if unseen:
        raise _RunStopped(RUN_REFUSED, unseen)
    board = A.board(root)
    iid, state, item = _run_slice(cfg, args, job, board, named=iid)       # the one the turn is told of, whatever runs by now
    if _run_done(iid, state, result):
        return None, None
    _run_ready(cfg, iid, state, item, board, W)
    _run_admit(cfg, args, job, iid, state)
    before = _run_head(root)
    known = A.role_session_ids(cfg, "implementer") if turn["first"] else None
    size = _run_size(cfg)
    result["turn"] = shown                                    # from here an interrupt leaves a turn running
    st.pop("child_pid", None)                                 # none of it is alive, and the turn puts its own there
    try:
        started, stopped = W.start_implementer_turn(root, cfg, st, turn, size, kind="run",
                                                    data={"slice": iid, "model": args.model, "effort": args.effort})
        if not stopped:
            W.save_state(root, st)
    except OSError as exc:
        if st.get("child_pid"):                               # it started, and what failed is its record
            shown.update(pid=st["child_pid"])
            raise _RunStopped(RUN_FAILED, f"the turn started (pid {st['child_pid']}) and could not be put on the watchdog's "
                                          f"record ({type(exc).__name__}: {exc}); `polyctl hold` stops it") from None
        result["turn"] = None
        raise _RunStopped(RUN_FAILED, f"the turn could not be started ({type(exc).__name__}: {exc}); {iid} stays running "
                                      "on the board") from None
    if stopped:
        result["turn"] = None
        code, why = stopped
        raise _RunStopped(RUN_LATER if code == "held" else RUN_REFUSED,
                          (f"held by {why} meanwhile" if code == "held" else why) + f"; {iid} stays running on the board")
    started["known"] = known
    result["turn"].update(pid=started["proc"].pid, log=started["log"], exit=started["exit"], seconds=0)
    return started, before


def _run_admit(cfg, args, job, iid, state):
    """Admit a new job as `polyctl board add` does and start its slice as `polyctl slice start` does: their checks,
    their lines, their records."""
    import contextlib
    import io
    import re
    from types import SimpleNamespace
    steps = []
    if state is None:
        title = " ".join(next(line for line in job.splitlines() if line.strip()).replace("·", "-").split())
        if len(title) > RUN_TITLE:
            title = title[:RUN_TITLE - 1].rstrip() + "…"
        steps.append((_board_add, SimpleNamespace(id=iid, title=title, acceptance=args.acceptance, needs=None, role=None)))
    if state != "running":
        steps.append((_slice_start, SimpleNamespace(text=iid, why="polyctl run", boundary_file=None)))
    for step, given in steps:
        said = io.StringIO()
        try:
            with contextlib.redirect_stdout(said), A.BoardEdit(cfg["root"], hold=True) as edit:
                code = step(cfg, given, edit)
        except ValueError as exc:                             # a board without the heading the item goes under
            raise _RunStopped(RUN_REFUSED, " ".join(str(exc).split())) from None
        if code:
            lines = [line for line in re.sub(r"\x1b\[[0-9;]*m", "", said.getvalue()).splitlines() if line.strip()]
            raise _RunStopped(RUN_REFUSED if code == 2 else RUN_FAILED,
                              (lines[-1] if lines else "the board did not take it").replace("REFUSED  ", "", 1))


def _run_head(root):
    try:
        return A._git_text(root, "rev-parse", "--verify", "-q", "HEAD") or None
    except RuntimeError:
        return None                                           # no commit yet


def _run_size(cfg):
    msgs, _ = A.session_paths(cfg)
    try:
        return os.path.getsize(msgs) if msgs else 0
    except OSError:
        return 0


def _run_wait(cfg, args, started, before, result, W):
    """Wait for a started turn, or for --wait, and put how it ended on the result and the watchdog's state."""
    from .storage import _exclusive_lock
    root, proc, turn = cfg["root"], started["proc"], result["turn"]
    code, since = started["exit"], started["at"]
    limit = None if args.wait is None else since + args.wait * 60
    while code is None and (limit is None or time.time() < limit):
        time.sleep(1)
        code = proc.poll()
        turn["seconds"] = int(time.time() - since)
    turn.update(exit=code, seconds=int(time.time() - since))
    if started["known"] is not None:
        A.settle_started_session(cfg, "implementer", started["known"])
    after = _run_head(root)
    if after and after != before:
        try:
            listed = A._git_text(root, "rev-list", "--reverse", f"{before}..{after}" if before else after)
            result["commits"] = listed.split()
        except RuntimeError:
            result["commits"] = [after]
    if code is None:
        result.update(outcome="running", reason=f"left running after {args.wait:g} minute(s); the watchdog knows the turn")
        return RUN_OK
    tail = None
    try:
        lock = os.path.join(W.STATE_DIR, W.CYCLE_LOCK.format(key=A.project_key(root)))
        with _exclusive_lock(lock, timeout=RUN_LOCK_SECONDS):
            st = W.load_state(root)                           # cycles have run meanwhile, and written it
            if code:
                child = st.get("child_pid")
                tail = W.turn_failed(st, started["log"], code)
                if child not in (None, proc.pid):
                    st["child_pid"] = child                   # a cycle ended this turn and started its own since
            else:
                st.pop("last_error", None)
                if st.get("child_pid") == proc.pid:
                    st.pop("child_pid", None)
            st["turn_exit_at"] = time.time()
            W.save_state(root, st)
    except LedgerLockTimeout:
        tail = W.turn_failed({}, started["log"], code) if code else None      # the turn's end is said all the same
    if code:
        result.update(outcome="failed", reason=f"the turn exited {code}: {tail or 'it wrote nothing'}")
        return RUN_FAILED
    result["outcome"] = "ended"
    return RUN_OK
