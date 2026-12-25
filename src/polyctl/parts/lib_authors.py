"""Who wrote a staged candidate, as somebody stated it: read, recorded for those exact bytes, and looked up again.

A part of src/polyctl/lib.py (#44): run in its namespace by `_part`, where it stands; it is not importable on
its own.
"""


# ---- a candidate's author is stated, never taken from a role (FAB-4945) ---------------------------------------

# polyctl called a reviewer "another model family" by comparing it with the configured implementer. The role says who
# is asked to write next, not who wrote what is staged: with Qwen in the role, DeepSeek reviewed the branch DeepSeek
# had written, and the record said another family had read it. polyctl cannot see which model wrote a change, so
# whoever hands the candidate over says so, and what they said is recorded with who said it. It is a claim, not proof.
AUTHOR_CHAIN = "polyctl-author-row-v1"
AUTHOR_FIELDS = ("family", "model", "tool")
AUTHOR_STATED = "stated"
AUTHOR_NOT_ESTABLISHED = "not established"
# The family stated for work a person wrote by hand: no model's, so every model reviewer is of another one.
AUTHOR_PERSON = "person"


def author_ledger_path(root):
    return os.path.join(root, ".polyctl", "ledger", "authors.jsonl")


def known_families(cfg):
    """The model families polyctl can hold a reviewer to here: those the shipped adapters declare, those this project's
    roles, reviewers and capability matrix declare, and those `review.author_families` adds.

    A family nobody declared is a misspelling or a name no reviewer can match, and either would make every
    reviewer "another family".
    """
    def words(blocks):
        return {str(block.get("family") or "").strip().lower() for block in blocks if isinstance(block, dict)}

    cfg = cfg if isinstance(cfg, dict) else {}
    reviewer = cfg.get("reviewer") if isinstance(cfg.get("reviewer"), dict) else {}
    fallbacks = reviewer.get("fallbacks") if isinstance(reviewer.get("fallbacks"), list) else []
    actors = cfg.get("actors") if isinstance(cfg.get("actors"), dict) else {}
    matrix = cfg.get("capability_matrix") if isinstance(cfg.get("capability_matrix"), dict) else {}
    models = matrix.get("models") if isinstance(matrix.get("models"), dict) else {}
    found = words(package_adapters().values()) | words(actors.values()) | words(models.values()) \
        | words([cfg.get(role) for role in ROLE_BLOCKS] + fallbacks) \
        | {str(name).strip().lower() for name in settings.get(cfg, "review.author_families")}
    return found - {"", AUTHOR_PERSON}


def parse_author(cfg, text):
    """One `--author` value, `FAMILY[,model=MODEL][,tool=ADAPTER]`, as {family, model, tool}; ValueError says why not.

    The family may be left to the tool, where its adapter declares one (`tool=codex`), by the rule every route's family
    is read by (declared_family): a family and an adapter that disagree name none, and a model name is never read as one.
    """
    fields = {}
    for at, part in enumerate(str(text or "").split(",")):
        key, equals, value = part.partition("=")
        key, value = (key.strip().lower(), value.strip()) if equals or at else ("family", part.strip())
        if key not in AUTHOR_FIELDS or key in fields or not value or not value.isprintable() or len(value) > 80:
            raise ValueError(f"{str(text)[:120]!r} is not FAMILY[,model=MODEL][,tool=ADAPTER]")
        fields[key] = value
    family, tool = str(fields.get("family") or "").lower(), fields.get("tool")
    if family == AUTHOR_PERSON:
        by = agent_harness_env() or (f"POLYCTL_ROLE={invoking_role()}" if invoking_role() else None)
        alone = _login_and_terminal()[1]
        if by or len(fields) > 1 or not alone:
            raise ValueError(f"{AUTHOR_PERSON} is stated alone, by a person in their own terminal, for work no model wrote"
                             + (f"; {by} is set here" if by else "" if alone else "; no terminal is attached here"))
        return {"family": AUTHOR_PERSON}
    if tool:
        if not load_adapter(tool, cfg.get("root")):
            raise ValueError(f"polyctl has no adapter {tool!r} (polyctl adapters lists them)")
        family, why = declared_family({"adapter": tool, "family": family})
        if not family:
            raise ValueError(f"tool={tool} names no family: {why}")
    known = known_families(cfg)
    family = family if family in known else tiers.family_name(family)       # `gemini` where only `google` is declared
    if family not in known:
        raise ValueError(f"{family or 'no family'!r} is no model family polyctl knows here, and an unknown one would make "
                         f"every reviewer another family; it knows {', '.join(sorted(known))}. The architect or a person "
                         "adds one with polyctl config set review.author_families <family>")
    return {key: value for key, value in (("family", family), ("model", fields.get("model")), ("tool", tool)) if value}


def author_text(author):
    """An author as `--author` takes it."""
    return ",".join([str(author.get("family"))] + [f"{key}={author[key]}" for key in ("model", "tool") if author.get(key)])


def _every_author(authors):
    """Each author once, in the order stated; one said again with more detail is that one."""
    kept = [author for author in authors if isinstance(author, dict) and str(author.get("family") or "").strip()]
    return [author for at, author in enumerate(kept)
            if author not in kept[:at] and not any(other != author and author.items() <= other.items() for other in kept)]


def author_statements(root):
    """Every recorded statement of who wrote a candidate, oldest first; raises where the ledger cannot be read."""
    from .storage import read_chained_jsonl
    return [row for row in read_chained_jsonl(author_ledger_path(root), AUTHOR_CHAIN) if isinstance(row, dict)]


def state_authors(root, cfg, candidate, authors, implementer=None):
    """Record who is said to have written exactly this candidate, who says so, and who held the implementer role then."""
    from .storage import append_chained_jsonl
    user, interactive = _login_and_terminal()
    said = grant_author(cfg)
    return append_chained_jsonl(author_ledger_path(root), scan_record({
        "at": int(time.time()), "candidate": candidate["digest"], "index_tree": candidate["index_tree"],
        "head": candidate["head"], "authors": authors,
        "stated_by": {"role": said["role"], "actor": said["actor"], "user": user, "interactive": interactive,
                      "harness": agent_harness_env(),
                      **({"implementer": implementer} if implementer is not None else {})}}), AUTHOR_CHAIN)


def stated_authors(statements, digest):
    """(authors, who stated them) for the candidate with this digest: every statement of it, never another's.

    A later statement adds to what was said of the same bytes and takes nothing back: an author left out the second
    time, to let a reviewer of that family in, still counts.
    """
    rows = [row for row in statements if digest and row.get("candidate") == digest and isinstance(row.get("authors"), list)]
    return _every_author([author for row in rows for author in row["authors"]]), \
        [dict(row["stated_by"], at=row.get("at")) for row in rows if isinstance(row.get("stated_by"), dict)]


def authorship_families(authorship):
    """The families an authorship record states, sorted; none where no author was stated or recorded."""
    authors = authorship.get("authors") if isinstance(authorship, dict) else None
    return sorted({tiers.family_name(author["family"]) for author in _every_author(authors or [])})


def committed_claim(statements, commit):
    """{authors, stated_by} stated for the candidate this commit landed - its tree, on its parent - or None."""
    heads = commit.get("parents") or [commit.get("parent")]
    digests = {row.get("candidate") for row in statements
               if row.get("index_tree") and row["index_tree"] == commit.get("tree") and row.get("head") in heads}
    said = [stated_authors(statements, digest) for digest in sorted(str(each) for each in digests if each)]
    authors = _every_author([author for each, _ in said for author in each])
    return {"authors": authors, "stated_by": [by for _, each in said for by in each]} if authors else None
