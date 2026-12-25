# Roles and actors

The two concepts are deliberately separate:

- A **role** is a *kind of thinking*: architect, implementer, reviewer, tester,
  bug-hunter, verifier, documenter.
- An **actor** is an *engine*: the orchestrating agent itself, or a named session of some
  agent CLI, with its own model and effort.

Keeping them apart is what lets you say *"bug-hunting moves to the sub-agent, development
comes back to me"* by editing one line, instead of rewriting a workflow.

## Actors

What polyctl reads is a table in `.polyctl/config.json`: `actors`, each the block a role runs with, and
`roles`, the actor that holds each of the three roles polyctl runs.

```jsonc
// .polyctl/config.json
{
  "actors": {
    "kiro": {"adapter": "kiro", "session": "auto", "model": "<model>", "effort": "max"},
    "lead": {"adapter": "claude-code", "session": "auto",
             "argv": ["claude", "--resume", "{session}", "-p", "{prompt}"]},
    "claude-code-reviewer-<model>": {"id": "claude-code-reviewer-<model>", "adapter": "claude-code",
                                     "argv": ["…"], "composed": true, "model": "<model>"}
  },
  "roles": {"implementer": "kiro", "architect": "lead", "reviewer": "claude-code-reviewer-<model>"}
}
```

`polyctl role set reviewer claude-code --model <model>` composed that reviewer from its adapter; a
reviewer's argv is never written by hand.

Mail addressed to `reviewer` or its configured actor carries `to_role: reviewer` and stays
out of the implementer's inbox and urgent commit checks, even when marked urgent. Model ids
containing slashes or longer than 40 characters are recognized after the same address
normalization `polyctl note` uses. Reviewers do not read that mailbox automatically; such a note
remains for a person to read (TRIAGE-3-LOW).

`polyctl doctor` checks every configured reviewer route, including capability-matrix bindings and
fallbacks, with the permission flags a review appends. Its `reviewer-tools` findings include
missing or widened read-only tool flags, such as Kiro's nonempty trust-tools list; correct the
route before retrying a review. File-based tool reviewers such as `openai-api` and `pr-agent`
are not subjected to tree-reading flags, on primary or fallback routes; their file contract
is checked when a review starts (TRIAGE-3-LOW).

Not built yet: actors and roles in a file of their own, the orchestrator itself as an actor,
and the roles beyond implementer, architect and reviewer.

<!-- not built: polyctl reads actors and roles from .polyctl/config.json and runs three roles -->
```yaml
# .polyctl/roles.yml
actors:
  self:   { adapter: self }                                     # the orchestrator itself
  kiro:   { adapter: kiro, session: sess_a1b2c3…, model: gpt-5.6-sol, effort: max }
  hunter: { adapter: codex, model: gpt-5.1-codex-max, effort: high }
  scribe: { adapter: antigravity, model: gemini-3-pro, effort: low }
```

In the design `self` is a first-class actor: the orchestrator is not a supervisor that only
delegates — it takes roles like anything else, and which roles it takes is a configuration
choice.

## Roles

| Role | Owns | Typical actor |
|---|---|---|
| `architect` | Contracts, boundaries, design decisions, spec text. | strong reasoning |
| `implementer` | Writes the code for one closed slice. | fast, high-context |
| `reviewer` | Semantic review against the contract. | **different family** from implementer |
| `tester` | Adversarial and fault-injection tests. | thorough, patient |
| `bug-hunter` | Finds defects in existing code with no slice assigned. | different family again |
| `verifier` | Re-runs gates independently; grants commit authority. | cheap; it runs commands |
| `documenter` | README, spec, changelog. | cheap model, low effort |

```yaml
roles:
  architect:   self
  implementer: kiro
  reviewer:    self
  tester:      kiro
  bug-hunter:  hunter
  verifier:    self
  documenter:  scribe
```

## Reassigning

```bash
polyctl role                              # current assignment table
polyctl role set implementer self         # take development yourself
polyctl role swap implementer reviewer    # exchange two roles' actors
```

A project without a table gets one from its role blocks the first time a role is set.
`polyctl role set` refuses an assignment that breaks separation of duties: the reviewer the same
actor as the implementer, or a reviewer no [review tier](#review-tiers) admits, refused in the
words `polyctl review` would use. The other roles in the table above
and the presets below are the shape it grows into; each new role must name the failure it
catches that no existing role catches.

A reassignment takes effect on the next slice. Work already in flight keeps its actor, so
you never orphan a half-finished lane. Until the running slice leaves, `polyctl role` shows the
assignment in force and the one that waits; another reassignment joins the one that waits
and is checked against it; and where a reviewer waits, `polyctl review` and `polyctl catchup` name it
rather than report that none is configured.

## Address roles, never names

**The role is the address. The actor's name is display, and the adapter's name is a
launch detail. Neither belongs in routing.**

This is not a rule against naming products. `src/polyctl/adapters/` names seventeen of them on
purpose, and that list is the point: polyctl is not written between one particular pair of tools,
it has to work between whichever pair someone runs — and a third party must be able to add
the eighteenth without forking (#77). Naming a harness is correct exactly where a harness is
what you mean: an adapter definition, a support matrix, a launch argv. What is forbidden is
core logic that knows *which* harness it is talking to (#76), and routing that knows *which*
actor holds a role.

Reassignment is the whole point of the table above, and it is worthless if the plumbing
has an actor's name baked in. It had: the urgent-message filter tested for a literal spelled
from the architect actor's own name, so a message to the architect was recognised only while
that particular actor held the role; the same literal appeared in the watchdog's wake prompt,
in the hold-release filename and in the Telegram bridge, and `polyctl note --to` defaulted to a
hardcoded implementer name. Swap either actor and the routing silently addresses nobody.

The line to hold:

| may name an actor or a model | must resolve through the role |
|---|---|
| adapter identity (`adapter: "kiro"`, the `kiro-cli` binary, its session store, its account/usage probes) | who a message is for or from |
| what a report displays to a human | which messages a filter selects |
| a preset's default assignment | the default of `--to` and friends |
| test fixtures that pin one concrete actor | any prompt polyctl generates |

Adapters are named on purpose: launching `kiro-cli` requires knowing it is `kiro-cli`.
That is a statement about a *tool*, not about who holds a *role*, and swapping the
implementer must never require touching it.

## Tandem: roles rotate on a tool repository

On a repository that builds tooling for the agents themselves, roles may rotate per slice:
the architect implements one slice while the implementer reviews it, and the next slice
swaps back. Set `repository.kind` to `tool` and reassign with `polyctl role set` or `polyctl role
swap`; a reassignment still waits for the running slice to end. On a product repository,
the default, the architect does not implement: `polyctl role set implementer <architect>` is
refused unless a person names it a hotfix with `--hotfix`.

What never rotates is the invariant: **the reviewer is not the author of the candidate**.
The author is whoever holds the implementer role when the slice runs, resolved from the
table, so after a swap the reviewer that runs the new implementer's engine, or declares its
family, is refused for every grant - whichever actor that is.

A slice landed under a review waiver is reviewed after it lands, when the table may name
another implementer, or none. So the grant under the waiver records who landed it - the role
of a turn polyctl started, the actor holding that role, its adapter and the family declared for
it - and `polyctl catchup` judges the retrospective review's independence against that author, not
against whoever implements now: a reviewer that declares the author's family, or no family, is
refused, and the implementer's own engine may review what another family wrote. The review's
header names the implementer configured when it runs, or says that none is, and that the range
is judged against its author. A family polyctl could not record is named by a person, with
`--author-family` and `--by`; polyctl never reads a
family from a model name. A split whose grant recorded its move proof, or that a person states
only moved code, has no reviewer to hold apart from its author: its waiver closes on the proof,
run on the commit that landed. A catch-up review is recorded as the waived slice's, whatever
slice runs while it is asked.

## The bug-hunter lane

The `bug-hunter` finds defects with no slice assigned. It runs as a read lane: no worktree,
no staging, no write to the repository, and it can never hold or influence a grant. Its
output is **leads, not verdicts**. `polyctl hunt` reads the next bounded slice of tracked files
(`hunter.files_per_run`, `hunter.bytes_per_run`) from a cursor that goes round the tree, and
mails at most `hunter.max_leads` new leads to the architect, who turns each into a backlog row or
discards it with `polyctl hunt discard <id>`. Each lead carries a fingerprint (file, symbol,
category), so a repeat is not sent again and a discard is remembered. A lead never blocks a
slice or raises a human alarm.

*In polyctl since slice LEADS-OPS: a hunt chooses its new leads, mails them and records them sent under
one lock, `.polyctl/hunter.lock`. Two hunts at once - the watchdog's and one started by hand - each read
the leads already sent before either recorded its own, so both sent the same lead, and in the same
minute the second hunt's mail was written over the first's.*

Every line of every tracked file up to `hunter.max_file_kb` is read in some hunt (BUG-HUNTER-3). A file that does not fit
what is left of a hunt's budget starts the next hunt, where it was passed over and the cursor
went on beyond it; a file larger than a whole hunt is read a piece a hunt, cut at a line - where
it can, before a definition or a heading - and its piece is headed with the lines it holds, so a
lead names the file's own line; it was read to its first `hunter.bytes_per_run` and never further.
The cursor keeps the file it stopped before by its name, so a file added above it moves nothing
into its place. A file past `hunter.max_file_kb` - a lock file, a bundle - is no source a hunt
goes through: it is passed over and named. A hunt that finds nothing it can read ends.

The hunter is configured as `hunter.argv` and refused unless it cannot write, by the same rule a
reviewer must meet: its command runs a harness polyctl ships that can review, with every flag of that
harness's `options.trust_none` in it. It runs that harness's own program, found as polyctl finds a
reviewer's - never one inside the repository, nor one named by a path from where it starts - and a
change to `hunter.argv` holds every hunt until a person has read it with `polyctl harness seen`
([safety.md](safety.md#a-reviews-and-a-hunts-command-is-held-as-a-turns-is)). It is asked in the project's `language`, and a lead is read in one shape in
either: `- [category] path:line symbol — what is wrong`. With the `hunter` feature switched on
(it is off by default) the watchdog starts one hunt every `hunter.every_hours`, detached, never
continuously. `polyctl hunt status` and `polyctl cost --features` count the runs, so its value can be judged
against what it spends. A cheaper model family suits it well: not good enough to hold a verdict,
good enough to find leads.

## Presets

```yaml
presets:
  solo:      { all: self }                                    # no sub-agent at all
  pair:      { implementer: kiro, rest: self }                # the default
  hunt:      { bug-hunter: kiro, implementer: self }          # inverted: you build, it hunts
  factory:   { implementer: [kiro, agy], reviewer: self }     # parallel implementers
  audit:     { reviewer: [self, hunter], implementer: none }  # review-only, nothing writes
```

## The separation-of-duties invariant

**The reviewer must not be the same actor as the implementer for the same slice.**

`polyctl` refuses that assignment rather than warning about it. A model reviewing its own work
shares its own blind spots, and the whole reason for a second agent evaporates. When only
one harness is available, the [review tiers](#review-tiers) say what may stand in: another
model of the same family once a person opts in, labeled as weaker independence, or a
person's own review.

## Review tiers

A candidate lands only on a review by someone who did not write it, and a model reviewing
the output of its own family shares that family's blind spots. Someone who runs a single
harness has one family to hand, so polyctl recognises three tiers. The tier is recorded with every
review and named wherever the review shows: the artefact's `- tier:` line, the review
ledger row's `tier`, `polyctl commit-ok`, `polyctl reviews` and `polyctl stats`.

| tier | who reviews | when polyctl accepts it | label |
|---|---|---|---|
| another model family | a model of a family other than every stated author's | always: the default, and the strongest | none |
| same family | another model of the author's family | only once a person has opted in, on the record | same family: weaker independence |
| person | a person, who reads the diff and records the verdict | always, through `polyctl person-review` | person review |

A review of a staged candidate whose author nobody stated stands in none of the three: it is recorded
`author-not-established` and labeled `author not established`.

One rule decides the tier. `polyctl role set`, the reviewer probe that `polyctl init`, `polyctl doctor` and
`polyctl prove` run, `polyctl review`, `polyctl commit-ok`, the [capability matrix](capability-matrix.md) and
`polyctl catchup` all ask it, and a reviewer no tier admits is refused in the same words everywhere,
naming the three ways forward.

**Same family.** The families are the ones the reviewer and the implementer declare, or their
adapters declare; the models are the ones the configuration names, as `model` or through the
adapter's model option in the reviewer's argv. The reviewer is admitted only when both declare
one family, both name a model and the two models differ. A person opts a project in with
`polyctl config set review.same_family labeled --by <name>`, or at init with
`polyctl init --implementer claude-code --review-tier same-family --by <name>`: the name, the login
and whether a terminal was attached go to `.polyctl/ledger/opt-ins.jsonl`. A value written into
`.polyctl/config.json` by hand is not in force, because an agent that edits files can write it, and
`polyctl doctor` names it. Withdrawn (`polyctl config set review.same_family refused --by <name>`), the
opt-in leaves every same-family review granting nothing. In a capability-matrix project the
opt-in makes a binding of the implementer's family and another model argument eligible; the
implementer's own binding never is.

### Who wrote the candidate

The implementer role says who is asked to write next, not who wrote what is staged. polyctl held a
reviewer to that role, so with Qwen in it DeepSeek reviewed the branch DeepSeek had written, and the
record said "another model family". Now whoever hands the candidate over states who wrote it:

```bash
polyctl review --author deepseek                                      # one family wrote it
polyctl review submit --author deepseek,model=<model>,tool=opencode   # its model and the tool too, where known
polyctl review --author tool=codex --author deepseek                  # two did; codex's adapter declares its family
```

- **A statement is a claim, not proof.** polyctl cannot see which model wrote a change. It records what was
  said and who said it - the role and actor polyctl started, if it did, the login, whether a terminal was
  attached and the agent harness the environment names - and checks none of it. An agent that states a
  family falsely has a false record under its name, not a review by another family.
- **What polyctl has on record is said beside it.** Where the families stated do not include the one of the
  implementer role, `polyctl review` and `polyctl commit-ok` print a `contradiction` line, and the review and the grant
  record it. It is what a false statement looks like, so read it.
- **An agent's statement adds an author and takes none away.** Any agent can make one, the one that wrote the candidate
  among them, so a reviewer is held to the families stated and to the implementer role as well: whoever that role keeps
  out with nothing stated stays out. That is its family as the block or its adapter declares it, and under
  `review.same_family` `labeled` its model too, where `opus` and `claude-opus-5-5`, or a model with and without its
  provider's prefix, its context size (`[1m]`) or its release date, are not taken for two. Where neither the block nor its adapter names a family, no reviewer can be
  shown to differ from it and all are refused: write `family` in the implementer block, which most adapters need, since
  few run the models of one vendor alone; the statement already made then stands, where the block names its model too. The role that counts is the one
  held when the statement was made; a role that moves on afterwards neither opens nor closes a review, so a role put
  aside while a statement was made and put back since shows only in the `contradiction` line.
- **A person's word sets the role aside.** Once a person made the statement - at a terminal, with no agent harness in the
  environment and no role's turn behind it - a reviewer is held to the authors stated alone, and a model of the
  implementer's family may review what another wrote.
- **It is about exact bytes.** It is kept in `.polyctl/ledger/authors.jsonl` for the staged candidate's digest, before
  a reviewer is looked for. A retry, a fallback, a submitted review's run, `polyctl collect-review`, `polyctl commit-ok`
  and `polyctl catchup` read it there; a candidate that changes needs its own. A later statement for the same bytes adds
  authors and takes none back; the same family stated again with its model or tool is that author, and `polyctl review`
  says so. `polyctl commit-ok --author` takes one too, as a candidate under a review waiver has no review to state it in.
- **Every author counts.** A reviewer or fallback of any stated family, or one that declares no family, is
  skipped with its reason and the next is asked. When none is left the review does not start, and says why
  for each. Under `review.same_family` `labeled` another model of an author's family may review, labeled,
  where that author's `model=` was stated. A review asked section by section is held to each reviewer that
  answered one, and stands in the weakest tier among them: where an author stated later is the family of any of
  them, it grants nothing and the candidate is reviewed again.
- **A closed reviewer still stops the review**, though the statement left it out: see
  [a reviewer that is closed](#a-reviewer-that-is-closed).
- **A family polyctl does not know is refused**, since a misspelt one would make every reviewer another family. It
  knows those the shipped adapters, the project's roles and its capability matrix declare, and those in
  `review.author_families`. `claude`, `gemini` and `gpt` are read as `anthropic`, `google` and `openai`. An unknown `tool=`
  is refused too. `--author person` states work no model wrote, and only in a person's own terminal.
- **With no statement, nothing is called independent.** The implementer role still picks who may review, as
  a guess and named as one. The review and its ledger row say `not established`, the commit carries no
  `Polyctl-Author` trailer, and `polyctl review` and `polyctl commit-ok` print a warning that names the slice and the session the
  implementer role names. For one release that is all; a later one refuses such a candidate.
  `polyctl config set review.unstated_author refuse --by <name>` refuses it now, and a value it does not take, such
  as `Refuse`, counts as `refuse`. A person's review needs no
  statement, and lite mode, which enforces nothing, only warns.

A review from before this reads `author not recorded`, and `polyctl commit-ok` treats it as one with no
statement. A retrospective review (`--commits`) is held to its range's author as before: see
[catch-up](features.md).

**Person.** A person reviews in two steps, so what they approve is exactly what they read:

```bash
polyctl person-review --by <name>                                        # the staged diff, what it is judged against, and their digest; records nothing
polyctl person-review --by <name> --verdict APPROVED --digest <digest>   # recorded on those bytes, or refused
polyctl person-review --by <name> --verdict NEEDS_CHANGES --digest <digest> --findings <file>
```

*In polyctl since slice REVIEW-TIERS-2: `--digest` is the whole SHA-256 the first step shows, as the
command it prints quotes it. Any 12 or more of its hex digits matched before, and 64 bits are
few enough that an author controlling the candidate could find a second diff sharing them and
swap it in after the person read the first.*

*In polyctl since slice REVIEW-PATH-HIGHS: the digest is of the diff and of the slice, boundary and
criteria shown with it. It was the diff's alone, and the board was read again when the verdict was
recorded, so a slice moved to running in between - one listing no criteria - had a person's approval
recorded with none, a criterion they found not met holding nothing up.*

A findings file holds one finding a line, `- [BLOCKER|HIGH|MEDIUM|LOW] file:line - what
breaks`; the counts are read from it and decide as a reviewer's do, so an approval with a
BLOCKER or HIGH finding is refused, and so is a rejection naming none. The review is bound to
the candidate exactly as a model's, and `polyctl commit-ok` grants on it as on any. It is a
person's command, as `polyctl waive` and `polyctl collect-review` are: `--by` never names an agent or a
role, the login and whether a terminal was attached are recorded beside the name, and no grant
polyctl checks admits it. It is not a flag of `polyctl review`, because every grant that lets an agent
run its own reviews would then admit a person's too. A person's approval cannot supersede a
rejection of the same bytes: stage the fix, or waive the review. A capability-matrix project
records reviews only from its declared bindings and refuses it.

**Catch-up** keeps its rule: a waived range is held to the family that wrote it, and no
same-family tier reaches it, since the grant recorded that family and never its model. Families stated for the
candidate with `polyctl review --author` are added to the one the grant recorded for the role that landed it, and never
replace it; the review's header calls them stated, not proven. Where no person made the statement, the family of
whoever held the implementer role when it was made, and when the grant was given, is held to as well, and where one of
them names no family the range waits, its author not established, until a person names the author with
`polyctl catchup --author-family <family> --by <name>`. A grant given in a session polyctl did not start records no
family. Where an author was stated for its candidate, the implementer role's stands in for it, and in a
capability-matrix project the range waits for a person instead; with nothing stated it waits in every project.
A commit of the lite window has no grant, so it is held to the families stated for it and to the role's as they
were recorded, in a capability-matrix project too. A
person's review of exactly the range (`polyctl person-review --commits <range> --by <name>`, with
the range `polyctl catchup --plan` names) holds whichever family wrote it, and `polyctl catchup` closes the
waiver on it with no reviewer started.

`polyctl doctor` names the active tier, and `polyctl doctor --check` names three problems: `no-implementer`
(nothing to compare a reviewer with, so no tier holds), `review-tier` (the configured reviewer
stands in none) and `review-opt-in` (a `labeled` value no person recorded). What polyctl cannot see
stays a limit: it compares the models the configuration names, not the one a session ran, so an
alias of the implementer's model passes as another; and it cannot know that no agent typed a
person's command, which is why the command is recorded, checked against agent names and kept
out of every grant, as a waiver is.

The same rule applies between `implementer` and `verifier`: whoever wrote the code does
not get to decide the gates passed.

## Why family diversity matters

In the run this project came out of, two consecutive approvals from the same reviewer
missed a real crash-recovery defect. An adversarial test written afterwards found it in
minutes. Different instruments, different blind spots — the role table is how you
guarantee you are using more than one.

Set it explicitly:

```yaml
role_models:
  implementer: { family: openai }
  reviewer:    { family: anthropic, not_family_of: implementer }
  bug-hunter:  { family: google }
```

## Heavy operations belong to one actor

Roles split *who decides*. They must also split *who spends the machine*, and that
second split is easy to miss until it breaks something.

A run on one laptop hit this directly. The implementer's slices were not failing on
logic; they were failing on contention. It had a 330-test suite, a shared 16 GB
machine, and other agents on it — so it spent five review rounds walking a
concurrency setting from 8 down to 1, killing orphaned runners from earlier attempts,
and re-running the suite to get one trustworthy number. None of those rounds produced
a line of product code, and every one of them counted against the slice's round
budget as if it had.

Adding parallel lanes there makes it strictly worse: each lane runs the same suite,
and they contend with each other instead of with the background.

So separate the work by weight, not only by role:

| Work | Where |
|---|---|
| Writing code, reading code, designing, reviewing | any lane, in parallel |
| Full test suites, builds, containers, benchmarks | **one actor, serialised** |

The lanes stay light and parallel; a single actor merges and runs the expensive
gates once, on a machine it is not fighting for. `polyctl verify` is that actor's
instrument — it already serialises the `full` profile for this reason. A gate marked
`"serialise": false` in `.polyctl/gates.json` runs without the machine lock; a run whose gates are all
marked so does not wait for it, and any other gate (`true`, or no key) takes the lock first.

The rule generalises past tests. Anything that saturates a shared resource — a
database restore, a Docker image build, an integration environment — is a
centralised operation, and treating it as parallelisable work costs rounds without
producing any.

## When the reviewer cannot review

`reviewer.fallbacks` in `.polyctl/config.json` is a list of further reviewer blocks
tried in order when the primary invocation is structurally unavailable. polyctl reports
permanent failures—missing/inaccessible executables, ordinary nonzero exits,
silence, and unknown failures—on the first occurrence and immediately advances.
Known non-transient spawn errnos (`ENOENT`, `ENOTDIR`, `EACCES`, `EPERM`,
`ENOEXEC`) map to the permanent spawn class; every other unrecognized OS error
maps to a separate unknown class that is also permanent and non-retryable. Only
timeouts, exit 75, `BlockingIOError`, and resource errnos that the running
platform actually exposes (`EAGAIN`, `EWOULDBLOCK`, `ENOMEM`, `EMFILE`, `ENFILE`,
`ETXTBSY`) are transient. Missing errno symbols are never assigned substitute
numbers, and unknown OS errors remain permanently closed. polyctl retries transient
route positions once after 30 seconds. Reviewer prose never changes that
classification.

An OS error that carries no errno stays in the unknown class on purpose. Without an
errno nothing tells a resource shortage that would clear from a fault that would
repeat, and a retry would spend a reviewer call and part of the review's budget on
a guess. Closing it costs one UNAVAILABLE review that a person or a later run can
repeat, which is the safe direction for a gate. The one errno-less failure treated
as transient is `BlockingIOError`, recognised by its type, because the type itself
names the resource condition. This is a decision with that cost, recorded here
rather than left to the order of the checks (backlog #101).

### A reviewer that is closed

A reviewer a person has decided to leave alone for now - its quota is kept for something else, or is
spent - is closed, so a review does not go to it only because the one before it could not answer:

```bash
polyctl reviewer                                                              # each reviewer, open or closed, and why
polyctl reviewer close <reviewer> --why "quota kept for the release" --until 2027-01-31
polyctl reviewer open <reviewer> --by <name>                                  # a person takes that away before then
```

A review that comes to a closed reviewer stops there. The reviewer is not started, its version is not asked
and no quota is rotated for it; no reviewer after it is tried, and no earlier one is retried. The review ends
UNAVAILABLE, with no verdict and exit 3, and says which reviewer is closed, why, until when, and why each one
before it gave no review. It holds wherever polyctl starts a reviewer: `polyctl review`, a submitted review, each
section of a sectioned one, a review of a landed range, catch-up, the second family an `enterprise` slice asks,
`polyctl ci review`, a tool reviewer, and the probe of `polyctl doctor`, `polyctl init`, `polyctl mode full` and `polyctl prove`.
The probe says `closed, not called`, and `polyctl doctor` lists each closed reviewer, one the probe did not come to
among them. A closed reviewer that a review does not come to changes nothing. The bug hunter is no reviewer,
and is not held. Closing takes back no review: what a reviewer approved before it was closed still grants for those bytes.

A review walks its reviewers in the order the project configured, and stops at the first closed one unless
one before it answered. That holds whatever else would have kept the closed one from running: one skipped because it is
of the [author's family](#who-wrote-the-candidate), or the implementer's, still ends the walk where it stands. Otherwise
`--author`, a claim any agent may make, would carry a review past a reviewer that only a person may open.

- **The end date** is written `YYYY-MM-DD` and nothing else, and is the last day the reviewer is closed: that
  whole day is closed by this machine's clock, and the reviewer opens by itself as the next day begins. polyctl
  prints that moment with its offset from UTC and keeps it, so a machine moved to another time zone does not
  move it. A day that has passed is refused. Without `--until` it stays closed until a person opens it.
- **The name** is the one the review prints: the reviewer's `id`, or its binding in a project with a capability
  matrix. A name the project has no reviewer by is refused, since it would close nothing. A reviewer configured
  again under another `id` is another reviewer; `polyctl reviewer` shows a mark that names none.
- **The mark** is kept in `~/.polyctl/closed-reviewers-<project>.json`, beside the configuration and not in it, so
  what a person accepted stays as accepted and `polyctl harness seen` is not asked again. It covers one project, with
  its linked worktrees. A mark that cannot be read counts as closed, and what is wrong with it is printed; where
  the file itself cannot be read every reviewer counts as closed, until a person runs
  `polyctl reviewer open --all --by <name>`. A file that is gone is a project with no mark, so whoever can delete it can
  open a reviewer: the mark keeps quota for later and is no guard against an agent.
- **Who** may close one is anyone, as anyone may place a hold: it only stops reviews, and grants nothing. Who
  closed it is recorded, and closing it again can only make it longer. Opening one before its date is a person's
  act, held as `polyctl harness seen` is
  ([safety.md](safety.md#harness-configuration-an-agent-changed-waits-for-a-person)).
- **A review already running** reads the mark each time it comes to a reviewer, and again after a wait for quota.
  A reviewer that has started is not stopped: `polyctl review cancel` stops it.

Reviewer executable discovery is bounded independently of environment cardinality:
polyctl examines at most the first 64 `PATH` directories, 32 built-in/version-manager
fallback directories, 16 Windows `PATHEXT` suffixes, and 8 distinct executable
candidates. A 30-second monotonic deadline starts before directory discovery; all
candidate `--version` waits share what remains, reserve the 5-second kill/drain
allowance, and retain the existing 25-second per-process ceiling. If the deadline
expires, polyctl keeps the first absolute executable already found rather than starting
another version subprocess.

*In polyctl since slice ACP-REVIEWER: a route that answers through ACP
([adapters.md](adapters.md#what-a-harness-says-it-supports-asked-in-acp)) fails in the same classes. A
turn past `review_timeout` is a timeout, and transient; a turn that ends at a token limit or in a
refusal gave no whole answer and is `acp-error`; an empty answer is silence; and a turn in which a tool
that changes something ran is `wrote`, permanent, whatever it answered. A review that came through ACP
records `transport: acp`, the adapter whose command answered and the name and release its agent gave,
in its evidence and its header; a sectioned review records it where every section came through one
adapter's agent.*

Each invocation runs from a disposable non-repository directory with inherited Git
bindings removed, which prevents an accidental relative `git stash`, `git add`, or
file write from changing the live candidate. This is mutation containment, not a
sandbox. The selected reviewer's identity is still recorded in the review artifact
and marked when it came from a fallback. `polyctl init` and manual `polyctl doctor`
additionally issue an exact-nonce probe and report the selected route, resolved
binary, version, and reason; scheduled `doctor --check` stays static and spends no
reviewer quota.

Where the candidate's author was stated, a reviewer is held to that author, with or without a capability
matrix ([above](#who-wrote-the-candidate)), and to the rest of this section as well until a person made the statement.

Configs without a capability matrix refuse a reviewer that runs as the
implementer's session, declares the implementer's family, or - where the two do
not both declare families - runs the implementer's engine, unless a review tier
admits it: another model of that family, once a person opted in. In that mode,
`reviewer.id` is the operator's actor declaration: polyctl refuses an exact match with
the implementer session, while the nonce probe proves transport liveness only—not
runtime actor attestation. Projects that need enforced declared separation opt
into the version-1 [capability matrix](capability-matrix.md): a reviewer with the
implementer's binding **or bound model family** is ineligible and is never
spawned, but for the opted-in same-family tier. Family comes only from the bound model declaration, so inline family
fields cannot spoof independence. Runtime-unavailable eligible reviewers still
advance in order; malformed substantive output is `INVALID` and does not trigger
approval shopping. A schema-valid reviewer response is kept in the review artifact after the
[credential scan](safety.md#7b-what-polyctl-writes-is-scanned-before-it-is-written): stdout is the answer,
or stderr when stdout is empty for a plain subprocess reviewer. The answer's prose is retained,
with credential-shaped strings redacted; reviewer state carries only closed metadata, not that prose. Every
unsuccessful response is terminal-only: repository review files, reviewer state,
notices, and strict evidence persist only POLYCTL-generated closed metadata such as kind,
exit code, binary, timeout, and attempt position. polyctl does not derive reset hints or
failure reasons from subprocess prose, and pattern-based diagnostic redaction is not
an authority mechanism.

If no reviewer is available, `polyctl review` exits 3 and writes a file whose verdict
is `UNAVAILABLE`. That file is not a round and never becomes NEEDS_CHANGES; the
implementer parks the review, and the watchdog nudges again when the window
reopens (`reviewer window reopened` in `polyctl watchdog explain`). `polyctl review
--commits <range>` reviews landed work after the fact — the way to close a
waiver.

*In polyctl since slice REVIEWER-STDIN: a reviewer's standard input is empty unless its prompt is
handed on it. `codex exec`, started from a shell whose input was a pipe nobody closed, waited for
more of its prompt there, spent no CPU, and was ended as stalled after ten minutes, twice.*

*In polyctl since slice RETRO-REVIEWER: a landed range can be reviewed again by another family. `polyctl review
--commits <range> --reviewer <actor> --slice <id>` reviews it with an actor of the project's table, held
to every rule `polyctl catchup --reviewer` holds one to, records the review as the slice that landed the range
and, without `--boundary`, judges it against the range's commit messages, as a catch-up review is. The
catch-up reviews of 2026-09-30 and 10-01 recorded no author family, and 83 of them were made by the
alibaba family while a Qwen model also implemented; their ranges are reviewed again so.*

*In polyctl since slice LEADS-REVIEW: a landed range is reviewed whole. `polyctl review --commits` and
`polyctl person-review --commits` built the range's diff whole while the artefact recorded `--paths`, so a
review said to judge part of a range had judged all of it; `--paths` with `--commits` is refused, and
narrows a staged candidate only. A reviewer's `review_timeout` is measured on the clock: it was the
timeout less the waits polyctl asked for, so the stall check's reading of the process table, the heartbeat
and a wait that overran were never counted. A route's share of the chain's budget is read after it has
waited for quota headroom, which can take minutes on the keyflip rotation lock: read before, the route
ran on that stale time past the walk's deadline, or started after it. What still runs of a reviewer's
process group once the reviewer has ended - a server or a watcher it started and that let go of its
pipes - is stopped and named, where only a timeout stopped the group; and the version probe polyctl runs on
each reviewer program leads a group of its own, so a probe that does not answer is stopped with what it
started, where it was stopped alone. Windows has no process groups, and nothing is looked for there once
a reviewer has ended ([windows.md](windows.md#still-open)).*
