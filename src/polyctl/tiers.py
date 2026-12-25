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

A tier is held to whoever wrote the work, as they were stated. Where nobody stated an author, the implementer role
stands in as a guess that picks a reviewer, and the review is recorded UNESTABLISHED: "another model family"
would be a claim nobody made (FAB-4945).

`polyctl role set`, the reviewer probe, `polyctl review`, `polyctl commit-ok`, the capability matrix and catch-up
all ask `tier`. What each knows about a reviewer and an author is gathered where it is known; which
tier that makes is decided here and nowhere else. Standard library only, and pure: nothing here
reads a file, a setting or a ledger.
"""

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
                       "and the author's model is stated; or a person's review of the candidate "
                       "(polyctl person-review --by <name>).")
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


def _is_the_implementer(reviewer, implementer):
    """Whether a reviewer the configured implementer would refuse is that implementer itself: its actor, or its model.

    Another model of the implementer's family is not. Where one of the two names no model they are taken for one when
    the reviewer runs the implementer's own program, since nothing shows them to be two.
    """
    if not implementer:
        return False
    if reviewer.get("actor") and reviewer["actor"] == implementer.get("actor"):
        return True
    if tier(reviewer, dict(implementer, known=True), same_family=True)[1] is None:
        return False
    models = [str(each.get("model") or "").strip().lower() for each in (reviewer, implementer)]
    if all(model and model != "auto" for model in models):
        return models[0] == models[1]
    return bool(reviewer.get("engine")) and reviewer["engine"] in (implementer.get("engines") or ())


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
      implementer - beside `stated`, what is known of the configured implementer, by the keys below; left out once a
                 person made the statement
      range    - a waived range under catch-up, held to `families`: recorded or named for it
      known    - an implementer is configured at all
      family, declared, model, actor - as for the reviewer
      engines  - the programs the implementer's adapter runs
    `same_family` is whether a person's opt-in into the same-family tier is in force.

    A refusal is a base - `author`, `person-family`, `tool-unnamed`, `range-unnamed`,
    `unnamed-family`, `author-family`, `implementer`, `family` or `engine` - and, where the opt-in is in force and
    still admits nothing, `/families`, `/model-unnamed` or `/model` after it. (None, None) is an
    implementer nobody configured: no tier can be established and nothing is refused, which
    `polyctl doctor` names as a problem rather than a review surface guessing a tier.
    """
    reviewer = reviewer if isinstance(reviewer, dict) else {}
    author = author if isinstance(author, dict) else {}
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
        # Who holds the implementer role now need not have written this, so its family is not held to: only the implementer
        # itself is, until a person says that another wrote it. A claim no person made lets no model review its own work.
        if not reviewer.get("declared"):
            return None, "unnamed-family"
        kin = [each for each in author["stated"] if each.get("family") == reviewer["declared"]]
        itself = _is_the_implementer(reviewer, author.get("implementer"))
        if not kin:
            return (None, "implementer") if itself else (INDEPENDENT, None)
        if not same_family:
            return None, "author-family"
        if not reviewer.get("model") or not all(each.get("model") for each in kin):
            return None, "author-family/model-unnamed"
        if str(reviewer["model"]).strip().lower() in {str(each["model"]).strip().lower() for each in kin}:
            return None, "author-family/model"
        return (None, "implementer") if itself else (SAME_FAMILY, None)
    if author.get("range"):
        # A waived range is held to the family that wrote it; nothing recorded its model (#65).
        families = author.get("families") or ()
        if not families:
            return None, "range-unnamed"
        if not reviewer.get("declared"):
            return None, "unnamed-family"
        return (INDEPENDENT, None) if reviewer["declared"] not in families else (None, "author-family")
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
    models = (reviewer.get("model"), author.get("model"))
    if not all(models):
        return None, base + "/model-unnamed"
    if str(models[0]).strip().lower() == str(models[1]).strip().lower():
        return None, base + "/model"
    return SAME_FAMILY, None
