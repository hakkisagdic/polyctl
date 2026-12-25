"""Who wrote a staged candidate, where a review and a grant ask: the statement taken, the reviewers it leaves, and what
is said and done where nobody made one.

A part of src/polyctl/cli.py (#44): run in its namespace by `_part`, where it stands; it is not importable on
its own.
"""

# How a person or an agent answers "who wrote this", wherever polyctl has to ask.
AUTHOR_HOW = "polyctl review --author <family>[,model=<model>][,tool=<adapter>], once for each family that wrote part of it"


def _refuses_unstated(cfg):
    """Whether a candidate with no stated author is refused, or only warned about (FAB-4945).

    `review.unstated_author` decides, and without it settings.UNSTATED_AUTHOR_DEFAULT. `refuse` is in force as
    soon as it is written. Going below what is in force is a person's act, as every setting in settings.RECORDED is: a
    `refuse` a person recorded holds after the config that said it was edited, and a `warn` below the default
    holds only on a person's record. Lite mode enforces nothing, this included.
    """
    if project_mode(cfg) == "lite":
        return False
    key = "review.unstated_author"
    if S.get(cfg, key) == "refuse":
        return True
    try:
        row = A.recorded_opt_in(cfg["root"], key)
    except Exception:
        return True                                         # a ledger that cannot be read loosens nothing
    said = row.get("value") if isinstance(row, dict) and str(row.get("by") or "").strip() else None
    return (said or S.default(key)) == "refuse"


def _candidate_authors(cfg, candidate, recorded=None):
    """(the authors stated for this candidate, who stated them); raises where the ledger of statements cannot be read.

    `recorded` is what a review or a grant of the candidate kept: its authors count with every statement made since.
    """
    authors, said = A.stated_authors(A.author_statements(cfg["root"]), candidate.get("digest"))
    if isinstance(recorded, dict) and recorded.get("candidate") == candidate.get("digest"):
        kept = recorded.get("stated_by") if isinstance(recorded.get("stated_by"), list) else []
        authors = A._every_author(list(recorded.get("authors") or []) + authors)
        said = kept + [each for each in said if each not in kept]
    return authors, said


def _candidate_authorship(cfg, candidate, recorded=None):
    """What is known of who wrote this candidate, for its review's record and its grant's, as _candidate_authors reads it.

    Where nobody stated an author, the implementer role is kept beside it as the guess it is, with the session it names.
    """
    authors, said = _candidate_authors(cfg, candidate, recorded)
    if authors:
        contradicts = _contradicted(cfg, authors, recorded, said)
        return {"state": A.AUTHOR_STATED, "candidate": candidate.get("digest"), "authors": authors, "stated_by": said,
                **({"contradicts": contradicts} if contradicts else {})}
    return {"state": A.AUTHOR_NOT_ESTABLISHED, "candidate": candidate.get("digest"), "guess": _implementer_guess(cfg)}


def _contradicted(cfg, authors, recorded=None, said=()):
    """[{role, harness, family}] of the implementer role as polyctl has it, where the authors stated do not include its
    family: now, when each statement in `said` was made, and as a review of the same bytes recorded it, since the role
    may have moved on or been put back.

    That is no fault by itself - the role says who is asked to write next - and it is what a false statement looks like.
    """
    from . import tiers as T
    impl = _implementer_guess(cfg)
    rows = recorded.get("contradicts") if isinstance(recorded, dict) \
        and isinstance(recorded.get("contradicts"), list) else []
    rows = [row for row in rows if isinstance(row, dict) and row.get("family")]
    then = [by["implementer"] for by in said if isinstance(by, dict) and isinstance(by.get("implementer"), dict)]
    for harness, family in [(impl.get("adapter"), impl.get("family"))] + [
            (role.get("adapter"), _role_family(role)) for role in then]:
        row = {"role": "implementer", "harness": harness, "family": family}
        if family and T.family_name(family) not in {T.family_name(each["family"]) for each in rows}:
            rows = rows + [row]
    named = A.authorship_families({"authors": authors})
    return [row for row in rows if T.family_name(row["family"]) not in named]


def _contradictions(authorship):
    """One line for each way an authorship record goes against what polyctl itself has on record."""
    rows = authorship.get("contradicts") if isinstance(authorship, dict) else None
    return [f"the author stated, {', '.join(A.authorship_families(authorship))}, does not include {row['family']}, the "
            f"family of the {row.get('role')} polyctl has on record"
            + (f" (harness {row['harness']})" if row.get("harness") else "")
            + ": the statement is a claim, and polyctl cannot tell which of the two wrote it"
            + ("" if _person_stated(authorship) else ", so a reviewer is held to both until a person states it")
            for row in (rows if isinstance(rows, list) else []) if isinstance(row, dict) and row.get("family")]


def _person_stated(authorship):
    """Whether a person made one of the statements: at a terminal, where the environment names no agent harness and polyctl
    started no role's turn, as every record of a person's act checks. It is a check of the environment, not a proof."""
    said = authorship.get("stated_by") if isinstance(authorship, dict) else None
    return any(isinstance(by, dict) and by.get("interactive") is True and not by.get("harness") and not by.get("role")
               for by in (said if isinstance(said, list) else []))


def _implementers_held(cfg, authorship):
    """Who held the implementer role when each statement of these bytes was made, whom a reviewer is held to beside the
    authors stated: nobody once a person made one of the statements, and the role as it stands now beside one that does not say.

    The role may move on after the candidate is handed over, and that neither opens nor closes a review of it.
    """
    if not _stated(authorship) or _person_stated(authorship):
        return []
    held, now = [], _implementer_now(cfg)
    for by in [by for by in authorship.get("stated_by") or [] if isinstance(by, dict)] or [{}]:
        role = by["implementer"] if isinstance(by.get("implementer"), dict) else now
        held += [role] if role and role not in held else []
    return _named_since(held, held + [now])


def _named_since(held, known):
    """`held`, where a role recorded with no family is replaced by what the same role - its adapter, model, program and
    actor - declares in `known`: a statement made before `family` was written in its block is no reason to wait for ever."""
    def same(role):
        return [role.get(key) for key in ("adapter", "model", "engines", "actor")]

    # With no model named, two roles of one adapter cannot be told apart, and neither completes the other.
    named = [role for role in known if role.get("adapter") and role.get("model") and _role_family(role)]
    out = []
    for role in held:
        if not _role_family(role):
            role = next((each for each in named if same(each) == same(role)), role)
        out += [role] if role not in out else []
    return out


def _role_family(role):
    """The one family a recorded implementer role goes by, or None: its block's and its adapter's where they agree, and a
    capability matrix's own."""
    from . import tiers as T
    return T.family_name(role.get("declared") if "declared" in role else role.get("family"))


def _held_at_grant(cfg, authorship):
    """Every implementer role a waived candidate's later review is held to beside the authors stated: those held when the
    statements were made and the one its grant is given under; nobody once a person made one of the statements."""
    if not _stated(authorship) or _person_stated(authorship):
        return []
    held, now = _implementers_held(cfg, authorship), _implementer_now(cfg)
    return held + ([now] if now and now not in held else [])


def _range_families(author):
    """(the model families a landed range is held to, sorted), [] where they are not established: the one rule for every
    review of work that landed before it was reviewed - a waived range under catch-up, a commit of the lite window, and
    either in a capability matrix (FAB-4945).

    They are the family the range's grant recorded, those stated for its candidate, those of whoever held the
    implementer role when each statement was made and when it was granted, and the one a person names for the run. A
    statement adds families and takes none away. Any agent can make one, so where no person did, it establishes nothing
    that was not without it where a role goes by no family anybody can name, or where a grant recorded none and nobody
    held the implementer role: the range waits for a person. A grant given in a session polyctl did not start records
    none either. The implementer role stands in for it there, as docs/roles.md says, but not in a capability-matrix
    project (`strict`), which takes a family from its bindings alone: that range waits too. A commit of the lite window
    has no grant, so neither holds of it.
    """
    from . import tiers as T
    author = author if isinstance(author, dict) else {}
    named = author.get("stated") if isinstance(author.get("stated"), dict) else {}
    claimed = author.get("claimed") if isinstance(author.get("claimed"), dict) else {}
    families = {T.family_name(author.get("family")), T.family_name(named.get("family"))}
    if _stated(claimed) and not named.get("family") and not _person_stated(claimed):
        roles = [role for role in author.get("held") or [] if isinstance(role, dict)]
        roles += [by["implementer"] for by in claimed.get("stated_by") or []
                  if isinstance(by, dict) and isinstance(by.get("implementer"), dict) and by["implementer"]]
        roles = _named_since(roles, roles)
        unrecorded = author.get("grant") and not author.get("family")
        if not all(map(_role_family, roles)) or (unrecorded and (author.get("strict") or not roles)):
            return []
        families |= set(map(_role_family, roles))
    return sorted((families - {None}) | set(A.authorship_families(claimed)))


def _implementer_now(cfg):
    """The implementer role as a statement records it, in the words a review judges by; {} where nobody holds it."""
    if not cfg.get("implementer"):
        return {}
    if M.is_strict(cfg):
        guess = _implementer_guess(cfg)
        return {"family": guess.get("family"), "model": guess.get("model")}
    return dict(_implementer_facts(cfg), adapter=A.block_adapter(cfg["implementer"]))


def _implementer_guess(cfg):
    """Who the implementer role names: its adapter, family, model and session, those that are known."""
    impl = cfg.get("implementer") if isinstance(cfg.get("implementer"), dict) else {}
    family, model = A.declared_family(impl)[0], _route_model(impl)
    if M.is_strict(cfg):
        try:
            identity = _resolve_matrix(cfg, require_independent=False)["implementer_identity"]
            family, model = identity["family"], identity["model_argument"]
        except M.MatrixError:
            family = None                                   # an inline family names none where a matrix decides
    guess = {"role": "implementer", "adapter": A.block_adapter(impl), "family": family, "model": model,
             "session": next(iter(sorted(_implementer_sessions(cfg))), None)}
    return {key: value for key, value in guess.items() if value}


def _prove_authors(cfg):
    """What `polyctl prove` states for its throwaway slice, which no model wrote: nothing while an unstated author is only
    warned about, and else the implementer role's family, as the slices this project lands would (FAB-4945)."""
    guess = _implementer_guess(cfg) if _refuses_unstated(cfg) else {}
    return [A.author_text({key: guess.get(key) for key in ("family", "model")})] if guess.get("family") else None


def _stated(authorship):
    """The authors an authorship record states; [] where it states none, or there is no record."""
    authors = authorship.get("authors") if isinstance(authorship, dict) else None
    return A._every_author(authors if isinstance(authors, list) else [])


def _authors_text(authorship):
    """The authors stated, each as `--author` takes it, on one line."""
    return "; ".join(A.author_text(author) for author in _stated(authorship))


def _stated_by(authorship):
    """'stated, not proven, by ...': who made the statements of an authorship record, and what polyctl saw of them."""
    by = []
    for each in authorship.get("stated_by") or []:
        if isinstance(each, dict):
            who = " ".join(str(each[key]) for key in ("role", "actor") if each.get(key))
            by.append(f"{who + ', ' if who else ''}login {each.get('user') or 'unknown'}, "
                      f"{'a terminal attached' if each.get('interactive') else 'no terminal attached'}"
                      + (f", in the agent harness {each['harness']} names" if each.get("harness") else ""))
    return f"stated, not proven, by {'; '.join(dict.fromkeys(by)) or 'nobody recorded'}"


def _authorship_line(authorship):
    """Who wrote a candidate and who said so, in one line, for a review's header and a grant's output."""
    if not isinstance(authorship, dict):
        return "not recorded: this review is older than the record of who wrote a candidate"
    if not _stated(authorship):
        guess = authorship.get("guess") if isinstance(authorship.get("guess"), dict) else {}
        named = guess.get("family") or guess.get("adapter")
        return A.AUTHOR_NOT_ESTABLISHED + (f"; the implementer role names {named}, which is a guess" if named else "")
    return f"{_authors_text(authorship)} - {_stated_by(authorship)}"


def _unstated_text(cfg, authorship, item, refused):
    """What polyctl says of a candidate nobody named an author for: which one, the session it was written in, what follows."""
    guess = (authorship or {}).get("guess") if isinstance((authorship or {}).get("guess"), dict) else {}
    session = guess.get("session") or next(iter(sorted(_implementer_sessions(cfg))), None)
    where = f"written in session {session}, going by the implementer role" if session \
        else "written in a session polyctl cannot name"
    what = f"slice {item}" if item else f"the staged candidate {str((authorship or {}).get('candidate') or '')[:19]}, " \
                                        "of no running slice"
    problem = S.resolve(cfg, "review.unstated_author")[2]
    then = f"it is refused ({problem or 'review.unstated_author'})" if refused \
        else "this version only warns, and a later version of polyctl refuses it"
    return (f"author not established: nobody stated which model family wrote {what}, {where}, so no reviewer is shown to "
            f"be independent of it; {then}. State it: {AUTHOR_HOW}")


def _state_authors_given(cfg, texts, candidate):
    """((the authors these `--author` values state, those stated before), None), recorded for this candidate, or
    ((None, None), why not)."""
    try:
        said = A._every_author([A.parse_author(cfg, text) for text in texts])
        if said and M.is_strict(cfg) and cfg.get("implementer") and not _implementer_now(cfg)["family"]:
            # Recorded now, it would hold these bytes to a role nobody can name, also once the matrix is put right.
            return (None, None), ("--author is not recorded: the capability matrix does not resolve, so it does not say "
                                  "which family holds the implementer role; put it right first (polyctl doctor)")
        before = _candidate_authors(cfg, candidate)[0] if said else []
        if said:
            A.state_authors(cfg["root"], cfg, candidate, said, implementer=_implementer_now(cfg))
    except ValueError as exc:
        return (None, None), f"--author: {exc}"
    except Exception as exc:
        return (None, None), f"--author could not be recorded: {exc}"
    return (said, before), None


def _review_authorship(cfg, args, person=False, say=print):
    """(who wrote the staged candidate as far as anybody stated it, None), or (None, why the review does not start).

    What `--author` says is recorded here for the bytes staged now, before a reviewer is looked for, so a review that
    is then refused, falls back or is asked for again is still held to it. (None, None) is nothing staged, or an
    index that cannot be measured, which the review reports itself. Warnings go to `say`: a submit prints its review's
    id before anything else, for whoever reads it back.
    """
    said = getattr(args, "authors", None) or []
    try:
        candidate = A.index_candidate(cfg["root"])
    except RuntimeError:
        return None, None
    if not candidate["changed_paths"]:
        return None, None
    (said, before), refused = _state_authors_given(cfg, said, candidate)
    if refused:
        return None, refused
    try:
        authorship = _candidate_authorship(cfg, candidate)
    except Exception as exc:
        return None, f"the record of who wrote the candidate cannot be read: {exc}"
    dropped = [each for each in _stated(authorship) if each not in said]
    if said and dropped:
        say(f"{C['dim']}stated before for these same bytes, and still counted: "
            f"{'; '.join(A.author_text(each) for each in dropped)}{C['reset']}")
    for each in before:
        if each not in _stated(authorship):
            say(f"{C['yellow']}stated again with more detail{C['reset']}: {A.author_text(each)} is now "
                + "; ".join(A.author_text(more) for more in _stated(authorship) if each.items() <= more.items()))
    for line in _contradictions(authorship):
        say(f"{C['yellow']}contradiction{C['reset']}: {line}")
    if not person and not _stated(authorship):
        refused = _refuses_unstated(cfg)
        item = args.pinned_slice if hasattr(args, "pinned_slice") else (A.running_slice(cfg["root"]) or {}).get("id")
        text = _unstated_text(cfg, authorship, item, refused)
        if refused:
            return None, text
        say(f"{C['yellow']}{text}{C['reset']}")
    return authorship, None


def _reviewers_past_authors(cfg, authorship):
    """(the reviewer routes that may review what these authors wrote, [(route id, why not)] of the rest), in chain order,
    where no matrix decides."""
    reviewer = cfg.get("reviewer") or {}
    sessions, left, out = _implementer_sessions(cfg), [], []
    for route in [reviewer] + [item for item in reviewer.get("fallbacks") or [] if isinstance(item, dict)]:
        if not route.get("argv"):
            continue
        refused = _review_decision(cfg, route, sessions, authorship=authorship)[2]
        if refused:
            out.append((str(route.get("id") or "reviewer"), refused))
        else:
            left.append(route)
    return left, out


def _author_leaves_none(cfg, authorship):
    """Why the stated authors leave no configured reviewer, or None: asked before a review is submitted, whose detached
    run could say it only in its log."""
    if not _stated(authorship):
        return None
    if M.is_strict(cfg):
        try:
            _resolve_matrix(cfg, authorship, require_independent=True)
        except M.MatrixError as exc:
            return "capability matrix: " + "; ".join(exc.problems[:3])
        return None
    left, out = _reviewers_past_authors(cfg, authorship)
    return _no_reviewer_past_authors(cfg, authorship, out) if out and not left else None


def _no_reviewer_past_authors(cfg, authorship, out):
    """Why nobody configured may review the candidate: who wrote it, each reviewer's reason, that it is closed too where
    it is, and what a person can do."""
    from . import tiers as T
    each = []
    for name, why in out:
        closed = _closed_reason(cfg["root"], name)
        each.append(f"{name}: {why}" + (f", and it is {closed}" if closed else ""))
    return (f"no configured reviewer may review this candidate, written by {', '.join(A.authorship_families(authorship))} "
            f"as stated: {'; '.join(each)}. A model reviewing its own family's output "
            f"shares its blind spots. {T.AUTHOR_WAYS_FORWARD}")


def _author_header(authorship):
    """A review artefact's author line: one for a staged candidate, none for a landed range, which has its own."""
    return [f"- author: {A.review_header_value(_authorship_line(authorship))}"] \
        + [f"- contradiction: {A.review_header_value(line)}" for line in _contradictions(authorship)] if authorship else []


def _submitted_author(state):
    """The author of a submitted review's candidate, as `polyctl reviews` shows it beside the verdict; '' before one."""
    if not state.get("verdict"):
        return ""
    authorship = state.get("authorship")
    if not isinstance(authorship, dict):
        return "  author not recorded"
    return "  author " + A.shown_text(", ".join(A.authorship_families(authorship)) or A.AUTHOR_NOT_ESTABLISHED)
