"""The review tiers: which one a reviewer stands in, decided in one place (REVIEW-TIERS).

polyctl lands code only after a review by a model family other than the one that wrote it. Someone
who runs a single harness could not meet that rule, and polyctl refused them three different ways:
`polyctl init` refused the single-harness profile its own documents recommended, `polyctl role set`
assigned a reviewer that `polyctl review` then refused, and the one configuration that worked - a
reviewer with no implementer - compared the reviewer with nobody. There are three tiers now,
each recorded with the review and labeled wherever the review shows:

- independent: a model of another family. The default, and the strongest.
- same-family: another model of the implementer's family. Only where a person opted in with
  `review.same_family` `labeled`, on the record, and every surface says SAME_FAMILY_LABEL.
- person: a person read the diff and recorded the verdict with `polyctl person-review`.

A tier is held to whoever wrote the work, as they were stated, and to the implementer role as well until a person made
the statement: an agent's word adds an author and takes none away. Where nobody stated an author, the implementer role
stands in as a guess that picks a reviewer, and the review is recorded UNESTABLISHED: "another model family"
would be a claim nobody made (FAB-4945).

`polyctl role set`, the reviewer probe, `polyctl review`, `polyctl commit-ok`, the capability matrix and catch-up
all ask `tier`. What each knows about a reviewer and an author is gathered where it is known; which
tier that makes is decided here and nowhere else. Standard library only, and pure: nothing here
reads a file, a setting or a ledger.
"""

import re

INDEPENDENT = "independent"
SAME_FAMILY = "same-family"
PERSON = "person"
TIERS = (INDEPENDENT, SAME_FAMILY, PERSON)
# What a review is recorded as that would be INDEPENDENT of a guessed author; no tier a person can choose.
UNESTABLISHED = "author-not-established"

LABELS = {INDEPENDENT: "another model family",
          SAME_FAMILY: "same family: weaker independence",
          PERSON: "person review",
          UNESTABLISHED: "author not established"}
SAME_FAMILY_LABEL = LABELS[SAME_FAMILY]

# `review.same_family`: its default, and the value a person opts in with.
REFUSED = "refused"
LABELED = "labeled"

# A route may not declare this family: only a review a person recorded is a person's.
PERSON_FAMILY = "person"

# What a refusal names as the ways forward, wherever a model reviewer of no tier is refused.
WAYS_FORWARD = ("Ways forward: a reviewer of another model family (polyctl role set reviewer <adapter> --model <model>); "
                "another model of the implementer's family, labeled, once a person opts in on the record "
                "(polyctl config set review.same_family labeled --by <name>); or a person's review of each candidate "
                "(polyctl person-review --by <name>).")
# A candidate whose author was stated is held to that author, whoever implements now (FAB-4945).
AUTHOR_WAYS_FORWARD = ("Ways forward: a reviewer or fallback that declares another model family (polyctl role set reviewer "
                       "<adapter> --model <model> --family <family>); another model of the author's family, labeled, "
                       "once a person opts in on the record (polyctl config set review.same_family labeled --by <name>) "
                       "and the author's model is stated; where the implementer role did not write it, that role is held to "
                       "as well until a person says so (polyctl review --author in their own terminal); or a person's "
                       "review of the candidate (polyctl person-review --by <name>).")
# A waived range records the family that wrote it and never its model, so no same-family tier reaches it.
RANGE_WAYS_FORWARD = ("Ways forward: a reviewer of another model family, or a person's review of the range "
                      "(polyctl person-review --commits <range> --by <name>).")


def label(tier):
    """The words every surface prints for a tier; '' for none."""
    return LABELS.get(tier, "")


def weaker(tier):
    """Whether a tier is one a surface must call out: anything below another model family."""
    return tier in (SAME_FAMILY, PERSON, UNESTABLISHED)


def held_to(tier, stated):
    """The tier to record: "another model family" only against a stated author, never against a guessed one."""
    return UNESTABLISHED if tier == INDEPENDENT and not stated else tier


def weakest(tiers):
    """The tier of a review several reviewers answered parts of: the weakest any of them stands in."""
    return next((each for each in tiers if each != INDEPENDENT), INDEPENDENT) if tiers else None


def family_aliases():
    """One vendor's family under the other names people write for it, by name. lib puts the vendor list's reader here: this
    module reads nothing, no core module names a harness (#76), and importing polyctl opens no adapter."""
    return {}


def family_name(value):
    """A family as polyctl compares it: lowercased, a vendor's other name read as the one its adapter declares; None for none."""
    name = str(value or "").strip().lower()
    return family_aliases().get(name, name) or None


def _model_name(value):
    """A model as polyctl compares it: lowercased, without the provider before it, the context size, tag or release date
    after it, and a version's dot as the dash other tools write; '' for none, or for `auto`."""
    name = str(value or "").strip().lower().rpartition("/")[2]
    name = re.sub(r"(\[[^\]]*\]|@[\w.-]+|:(latest|free)|-20\d{6})+$", "", name).replace(".", "-")
    return "" if name == "auto" else name


def _may_be_one_model(one, other):
    """Whether two model names can be one model: the same name, or a name with no version (`opus`) that is a word of the other.

    Such a name stands for whatever version its tool runs now, so it is not shown to be another model than any of them.
    """
    one, other = _model_name(one), _model_name(other)
    return one == other or any(short.isalpha() and short in re.split(r"[^a-z]+", long)
                               for short, long in ((one, other), (other, one)))


def _another_model(reviewer, authors, base):
    """The same-family tier's answer for a reviewer of these authors' family: (SAME_FAMILY, None), or (None, why not)."""
    if not _model_name(reviewer.get("model")) or not all(_model_name(each.get("model")) for each in authors):
        return None, base + "/model-unnamed"
    if any(_may_be_one_model(reviewer["model"], each["model"]) for each in authors):
        return None, base + "/model"
    return SAME_FAMILY, None


def _kept_out_by_role(reviewer, implementer, same_family):
    """Why the implementer role keeps a reviewer out where an agent, or nobody polyctl can tell to be a person, says that
    another wrote the candidate; None where it does not.

    Any agent can make a statement, the one that wrote the candidate among them, so it adds an author and never takes the
    implementer away: what is refused with nothing said is refused still, and a role whose family nobody can name keeps
    everyone out, as a reviewer of no family is kept out.
    """
    if reviewer.get("actor") and reviewer["actor"] == implementer.get("actor"):
        return "implementer"
    known = dict(implementer, known=True)
    refused = tier(reviewer, known, same_family)[1]
    if refused:
        return refused
    if not implementer.get("declared"):
        return "implementer-unnamed"
    # What each declares, its adapter included, where a role or a route does not write its family itself.
    return tier(dict(reviewer, family=reviewer["declared"]), dict(known, family=implementer["declared"]), same_family)[1]


def _named(side):
    """What is known of a reviewer or an author, with its families as polyctl compares them."""
    side = dict(side) if isinstance(side, dict) else {}
    return dict(side, **{key: family_name(side[key]) for key in ("family", "declared") if side.get(key)})


def tier(reviewer, author, same_family=False):
    """(tier, None) for the tier a reviewer stands in against the author of what it reviews, or (None, refusal).

    `reviewer` is what is known of the reviewer, each key optional:
      person   - a person read the diff and recorded the verdict; nothing a route declares sets it
      identity - it runs as the author: the implementer's session, or its capability binding
      tool     - it is a tool that reaches many model families through its provider
      family   - the family it states itself, lowercased
      declared - the family it or its adapter declares, None when none does or the two disagree
      model    - the model it runs
      engine   - the program it runs
      actor    - the actor of the project's table it is, where it is one
    `author` is what is known of whoever wrote the work:
      stated   - who wrote a staged candidate, as stated for it: [{family, model}], every one of them held to
      implementers - beside `stated`, who held the implementer role when each statement was made, each by the keys
                 below; left out once a person made one of them
      range    - a waived range under catch-up, held to `families`: recorded or named for it
      known    - an implementer is configured at all
      family, declared, model, actor - as for the reviewer
      engines  - the programs the implementer's adapter runs
    `same_family` is whether a person's opt-in into the same-family tier is in force.

    A refusal is a base - `author`, `person-family`, `tool-unnamed`, `range-unnamed`,
    `unnamed-family`, `author-family`, `implementer`, `implementer-unnamed`, `family` or `engine` - and, where the opt-in is in force and
    still admits nothing, `/families`, `/model-unnamed` or `/model` after it. (None, None) is an
    implementer nobody configured: no tier can be established and nothing is refused, which
    `polyctl doctor` names as a problem rather than a review surface guessing a tier.
    """
    reviewer, author = _named(reviewer), _named(author)
    if reviewer.get("person"):
        return PERSON, None
    if reviewer.get("identity"):
        return None, "author"
    if PERSON_FAMILY in (reviewer.get("family"), reviewer.get("declared")):
        return None, "person-family"
    if reviewer.get("tool") and not reviewer.get("family"):
        # A model name is not a family, and a tool's provider reaches many (#86).
        return None, "tool-unnamed"
    if author.get("stated"):
        # Who holds the implementer role now need not have written this, and only a person's word shows that it did not.
        if not reviewer.get("declared"):
            return None, "unnamed-family"
        kin = [each for each in author["stated"] if family_name(each.get("family")) == reviewer["declared"]]
        if kin and not same_family:
            return None, "author-family"
        stands, refused = _another_model(reviewer, kin, "author-family") if kin else (INDEPENDENT, None)
        if refused:
            return None, refused
        for implementer in map(_named, author.get("implementers") or ()):
            refused = _kept_out_by_role(reviewer, implementer, same_family)
            if refused:
                return None, refused
            if implementer["declared"] == reviewer["declared"]:
                stands = SAME_FAMILY
        return stands, None
    if author.get("range"):
        # A waived range is held to the family that wrote it; nothing recorded its model (#65).
        families = author.get("families") or ()
        if not families:
            return None, "range-unnamed"
        if not reviewer.get("declared"):
            return None, "unnamed-family"
        return (INDEPENDENT, None) if reviewer["declared"] not in map(family_name, families) else (None, "author-family")
    if not author.get("known"):
        return None, None
    stated = (reviewer.get("family"), author.get("family"))
    if all(stated):
        if stated[0] != stated[1]:
            return INDEPENDENT, None
        base = "family"
    elif reviewer.get("engine") and reviewer["engine"] in (author.get("engines") or ()):
        # One engine serves many models; with families unstated, sharing it is sharing the author (#65).
        base = "engine"
    else:
        return INDEPENDENT, None
    if not same_family:
        return None, base
    declared = (reviewer.get("declared"), author.get("declared"))
    if not all(declared) or declared[0] != declared[1]:
        return None, base + "/families"
    return _another_model(reviewer, [author], base)
