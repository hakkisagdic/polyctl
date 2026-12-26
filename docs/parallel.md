# Parallel execution

Two independent axes: many **projects** at once, and many **lanes** inside one project.
They have completely different hazards, so treat them separately.

## Axis 1 — many projects

```bash
polyctl projects                       # every workspace with a local agent session
polyctl fleet                          # one row per project, what needs a human first
polyctl watch --all                    # the same rows, live
polyctl -C ~/work/acme-api status      # any command, against another project
```

State lives per project in `.polyctl/` (config, board, ledgers); the machine's registry at
`~/.polyctl/projects.json` only maps project names to paths. Nothing is shared between projects,
so a runaway lane in one cannot touch another.

A project keeps its directory name unless another live project holds it, compared without
case. Then its key adds 8 hex digits of its resolved path's hash, lengthened to 12, 16 or
64 if those names are held too, with a numbered suffix if even the full hash is occupied.
No live project's registry row is replaced. Collision reports omit roots whose `.polyctl/`
directory is gone.

This axis is cheap. The only shared resource is your machine.

*In polyctl since slice JSON-OUTPUT: `polyctl fleet --json` prints the rows as one JSON document and nothing
else on stdout, `{"at": …, "projects": […]}`: `at` is when they were read, in epoch seconds, and
each project, in the panel's order, has `name`, `root`, `state`, `seconds_since_write`, `doing`,
`session` (`id`, `how` and `why`, as the implementer's `session` in `polyctl status --json`, or null
with no implementer), `running`, `queued`, `blocked`, `dirty_files`, `mail_waiting`,
`spinning_minutes` and `has_source`. [surfaces.md](surfaces.md) lists what `polyctl status --json`
holds.*

## Axis 2 — many lanes in one project

A **lane** is one actor working one slice in one workspace. Lanes are where the real
hazards live, and there are two kinds:

| Lane kind | Workspace | Can run in parallel with |
|---|---|---|
| **write lane** | its own git worktree, exclusive | any other write lane (different worktree), any read lane |
| **read lane** | the canonical checkout, read-only | anything |

Bug-hunting, review, analysis and documentation-reading are read lanes: they need no
worktree and can all run at once. Implementation, test-writing and refactoring are write
lanes and each needs its own worktree.

### A write lane: one worktree per board item

*In polyctl since slice LANE-START: `polyctl lane start`, `polyctl lane list` and `polyctl lane remove`, and the
`lane.*` settings that prepare a lane ([configuration.md](configuration.md)).*

*In polyctl since slice LEADS-OPEN: a lane record nested beyond the JSON parser's
limit is listed as unreadable, just like malformed JSON, without hiding the
other lanes or ending a removal's inventory. Inspect and repair that record
before relying on its lane state.*

```bash
polyctl lane start B3        # a READY board item gets a worktree of its own, on a branch of its own
polyctl lane list            # each lane this checkout started: its state, its item's, what it holds
polyctl lane remove B3       # retire it; refused while it holds changes nobody committed
```

`polyctl lane start` makes a lane only for an item that is on the board and READY - queued, with
every `needs:` landed and waiting on no one, as `polyctl board ready` lists it. It refuses any other
item, and one that already has a lane, saying why and making nothing. The lane is a git worktree
at `<main checkout>-lanes/<lane>`, beside the main checkout and never inside another worktree, on
a new branch `lane/<lane>` from the HEAD of the checkout that started it. `<lane>` is the item's
id with each run of characters a directory or a branch cannot hold made one hyphen, so
`ACME-187/1` is worked on `lane/ACME-187-1`. The lane is recorded in `.polyctl/lanes/<lane>.json` of the
checkout that started it, and that checkout lists and removes it; another checkout of the
repository refuses to start one over it, naming the worktree that stands there. A record names
directories on this machine, so `.polyctl/lanes/` holds a `.gitignore` of its own that keeps all of it
out of the repository, whatever the project's `.gitignore` says. Starting a lane leaves the board
as it was: the item moves on it as any slice's does.

Before a lane is reported ready, the settings prepare it, in this order: `lane.link_paths` are
linked from the main checkout, `lane.env` is written as `NAME=value` lines into `lane.env_file`,
and `lane.post_create` runs in the lane with those variables, as an argument list and never a
shell string, within `lane.post_create_timeout` seconds; what it prints goes to
`.polyctl/lanes/<lane>.log`. `{item}`, `{lane}` and `{path}` in a value or an argument stand for the
lane's own, so each lane can have its own port or database. Nothing is put over what the lane's
branch already has. When a step fails, polyctl says which and why, records the lane as failed and
leaves its worktree where it is for inspection: it is never reported ready. A setting polyctl cannot
use - one string where `lane.post_create` takes a list of words, a path that climbs out of the
checkout - refuses the start before anything is made, since a lane prepared other than its
settings say would be called ready unprepared. When git cannot add the worktree at all, polyctl
removes the branch it made for it too, so nothing is left to refuse the next start.

What polyctl puts in a lane, git ignores there: a link whose target is this machine's main checkout,
or a file holding a lane's port and secrets, would otherwise go into the next `git add -A`. The
usual `node_modules/` ignores a directory and not a link at that name, so where the branch's
ignore rules would not ignore what polyctl puts there, polyctl adds a line naming exactly it, such as
`/node_modules`, to the repository's own `.git/info/exclude`. Every worktree of the repository
reads that file and nothing commits it; the main checkout ignores the name too.

*In polyctl since slice HARNESS-CONFIG: `polyctl lane start` refuses, and makes nothing, while the checkout it
starts from holds a change to what a harness reads - hooks, plugins, MCP servers, instructions - that no
person has seen, or one it cannot read, and names each change and `polyctl harness seen --by <name>`, which
records it. A lane links its paths from that checkout and runs its post-create command, an agent's own
among the commands it can name, in what it made; one that appears while git makes the lane fails it
with the command not run ([safety.md](safety.md#harness-configuration-an-agent-changed-waits-for-a-person)).*

A Ctrl-C, SIGTERM or SIGHUP while `lane.post_create` runs stops the command with everything it
started, since it runs in a process group of its own that the terminal's signals never reach,
and the lane is recorded as failed. A polyctl killed outright can stop nothing: `polyctl lane list` then
shows the lane preparing while its command runs on, and `polyctl lane remove` stops that command
before it retires the lane.

*In polyctl since slice LEADS-INSTALL: a start stopped this way exits 130 whatever reading the lane's
record to say what it holds raises; a record nested deeper than the parser reads replaced the
interrupt, and its exit with it.*

`polyctl lane remove` refuses a lane whose worktree holds changes nobody committed, other than the
links and the file polyctl put there, or a review in flight, and names them. Otherwise it removes
polyctl's links first, so nothing can reach through one into the main checkout, and retires the rest
as `polyctl worktrees prune` does: the lane's `.polyctl/` state, review artefacts and the mailbox archived, its branch tip kept at
`refs/polyctl/archive/lane/<lane>-<stamp>`, its worktree and its branch removed. A lane whose
directory someone deleted is retired all the same. Both status rechecks during removal
use the lane's prepared-file rules, even if Git's ignore entries have disappeared;
new uncommitted user files still stop removal. A lane's unmerged commits are preserved
by the archived branch tip (TRIAGE-3-MEDIUM). `polyctl remove` refuses while a lane stands:
the lane's record is in `.polyctl/`, and without it no polyctl command could retire the lane.

Not built yet: a lane's role, read lanes, and one panel for every lane. Today a review runs in
the background through `polyctl review submit` and a bug hunt through `polyctl hunt`.

<!-- not built: a lane's role, read lanes and the lanes panel are a design; polyctl lane starts write lanes only -->
```bash
polyctl lane start impl-updater  --role implementer
polyctl lane start hunt-races    --role bug-hunter            # read lane, no worktree
polyctl lane start review-slice  --role reviewer              # read lane
polyctl lanes                                                 # status of all lanes
polyctl lane stop impl-updater
```

## The four hazards

**1. Two writers on one session.** Injecting a prompt into a session that is mid-turn
corrupts its transcript. Every drive call is idle-guarded — status *and* write-age, ANDed.
A lane never shares a session with another lane.

**2. Two writers on one working tree.** Two agents editing the same checkout produce
interleaved, unreviewable diffs. Write lanes get separate git worktrees: `polyctl lane start`
makes one per board item and refuses a second lane for an item that has one.

**3. The git stash stack is shared across worktrees.** This one surprises everybody: stash
is repository-global, so a `git stash pop` in one lane can restore another lane's work.
`polyctl` forbids bare stash in lane instructions and uses temporary WIP commits instead.

**4. Machine exhaustion.** Five parallel test suites will swap a laptop into uselessness,
and each lane individually looks reasonable. `polyctl verify` and `polyctl merge-check` hold one
machine-wide lock while a project's gates run, and a run that finds it held waits up to
`--wait` seconds, then refuses rather than start a second suite - whether the holder runs for
another project or for the same one ([gates.md](gates.md#serialisation-and-machine-pressure)).
`polyctl lock -- <command>` puts any other heavy command under the same lock, so an implementer's
`polyctl lock -- npm test` and the architect's `polyctl verify` in one checkout no longer run two suites
together. Once a run holds the lock it reads the machine - memory free, swap-ins a second and
disk free on the home volume - and waits up to `--wait` again while one is past its limit, then
refuses rather than thrash ([gates.md](gates.md#serialisation-and-machine-pressure)).
`polyctl lane start` reads it too, the last thing it asks before it makes anything, and refuses at
once: it waits for no lock. It also refuses a lane past `limits.max_write_lanes`, 2 by default,
counting every lane this checkout's `.polyctl/lanes/` records, whatever its state, so a failed lane
counts until `polyctl lane remove` retires it. The limits are settings
([configuration.md](configuration.md)):

```bash
polyctl config set limits.max_write_lanes 3                             # this project's lanes
polyctl config set limits.refuse_above_swapins_per_sec 2500 --machine   # the machine's, for every project
```

*In polyctl since slice MACHINE-PRESSURE: the machine is read before a gate run, `polyctl lock` and a lane
start, and lanes are capped, where `polyctl lane start` made a lane whatever the machine's load and
however many stood. The design named three limits; `max_concurrent_gates: 1` is the machine gate
lock itself and has no setting, and the other two are `limits.max_write_lanes` and
`limits.refuse_above_swapins_per_sec`, beside the free memory and free disk floors.*

Of the three, gate serialisation is the important one. Lanes can *think* in parallel; they
should not all *run the test suite* in parallel. The machine gate lock does it ([gates.md](gates.md)):
`polyctl verify`, `polyctl merge-check` and `polyctl lock -- <command>` hold one lock for the whole machine,
and a run waits for whoever holds it - another project, a lane in another worktree, or
another run in the same checkout.

*In polyctl since slice GATE-LOCK-SAME-ROOT: `polyctl verify` and `polyctl merge-check` wait for a run in the
same checkout too. They waited only for a holder in another checkout, so two actors sharing one -
an implementer running `polyctl lock -- <suite>` while the architect ran `polyctl verify` - ran their
suites at once.*

## Integration: a merge queue, not a free-for-all

Parallel lanes converge serially. The architect owns a queue:

1. A lane finishes and reports; it does not merge itself.
2. The verifier runs the gates **on the merge result**, not on the lane in isolation —
   two independently green lanes can be red together.
3. Green lands squashed: `git merge --squash <lane>` stages the merge result as one candidate, which
   goes through `polyctl verify`, `polyctl review`, `polyctl commit-ok` and `polyctl commit` as any slice does - a grant
   binds one parent, and polyctl lands no merge ([gates](gates.md#a-commit-names-its-grant)). Red goes back
   to its lane with the failure.
4. One merge at a time, in queue order.

Step 2 is `polyctl merge-check`, which records the run ([gates.md](gates.md)):

```bash
polyctl merge-check impl-updater          # the full profile on HEAD merged with impl-updater
```

Not built yet: the queue itself, so its order is the architect's.

<!-- not built: the merge queue is a design; polyctl has no queue command -->
```bash
polyctl queue                    # what is waiting to integrate
polyctl queue merge impl-updater # verify-then-merge, one lane
```

## Addressing in the mailbox

With parallel lanes, messages carry a lane:

```
20260904-1030-architect-to-implementer@impl-updater-DECISION-branding.md
```

An actor reads only messages addressed to a role it currently holds in a lane it owns.
Everything else in the directory it leaves alone.

## A worktree lives as long as its slice

A worktree per lane is cheap to create and easy to forget: seven stood on one machine,
one per slice, none removed when its branch landed, each a full checkout with its own
state and stale reviews, and a merged one still listed as if it were live. `polyctl
worktrees` lists every worktree with what keeps it; `polyctl worktrees prune` retires the
ones that may go, as a dry run until `--yes`.

A worktree may go when its branch is merged into the default branch, when the board
rejected the slice that owns it (`worktree: <path>` or `branch: <name>` on the item), or
when its directory is already gone. It is never removed while it holds product changes
nobody committed, a review in flight, or the command that is asking. A change in a file marked `skip-worktree`
or `assume-unchanged`, which `git status` passes over, keeps it too. The mailbox is no product
under the name the project configured (`mailbox`) and no other: where that is not `agent-mail`,
uncommitted files in an `agent-mail/` are changes that keep the worktree. Retiring one copies
its `.polyctl/` state, review artefacts, the mailbox and a harness's own directory, such as
`.claude/`, that holds uncommitted files, ones git ignores among them, to `~/.polyctl/archive/<project>/`,
keeps its branch tip reachable as `refs/polyctl/archive/<branch>-<stamp>`, and a commit checked out on no
branch, now or before a branch was checked out again, as `refs/polyctl/archive/detached/<commit>-<stamp>`, removes the worktree and the branch, and
runs `git worktree prune` so no administrative file is left behind. Anything else git ignores, such as an
`.env`, is deleted with the worktree and archived nowhere: both the dry run and the removal name it, and never print
what it holds. A commit that `git reset`, an amend or a rebase left behind is not kept: git was told to drop it. Where
the worktree's own log of `HEAD` cannot be read, or is gone, the worktree stays, unless `core.logAllRefUpdates` is off, and the next one is looked at. A commit made after polyctl read the worktree keeps it, and so does a `reviews` or `mailbox` name
such as `a/../notes`, which polyctl does not copy by, while that folder holds uncommitted files. `polyctl doctor` names the
worktrees that may go, with their size on disk. A lane's worktree is listed there too, and
kept: a lane starts at its base, so it reads as merged the moment it starts. `polyctl lane remove`
retires a lane, knowing the links and the file polyctl put in it.

Before any Git worktree removal or prune, polyctl reads the repository's common Git
directory, including when called from a linked checkout. If its `worktrees` folder
or any entry inside it is a symbolic link or Windows junction, cleanup fails and
names the link to remove: polyctl prunes no worktree while it is there. The folder is
looked up by path, so a filesystem that folds case also checks a folder named
`Worktrees`. A non-directory entry or unreadable administration stops cleanup too. This applies to lane
and slice cleanup and the temporary worktrees used by `polyctl merge-check` and
`polyctl prove`; an ordinary stale worktree is still pruned. A refusal fails merge-check
or prove, but an ordinary Git cleanup error after this check is reported on one
line and leaves the verdict unchanged; cleanup remains best-effort. An add that
made no worktree triggers no Git cleanup. Prove's final line says whether its
throwaway worktree is gone, remains at the named path, or was never made (PRUNE-LINKS).

A merge into either the local default branch or its `origin/` tracking branch is enough
for retirement. An unreadable Git status keeps the worktree and says why; removal reads
status again before retiring it and refuses newly uncommitted product changes. Inspect
the worktree and save those changes before retrying (TRIAGE-3-MEDIUM).

## What not to parallelise

- **Contract decisions.** One architect. Two agents deciding boundaries independently
  produce two incompatible designs and no way to tell which is right.
- **Anything touching the same files.** Split by module boundary, not by task count.
- **The first slice of a new subsystem.** Establish the shape serially, parallelise after.

Parallelism buys wall-clock time and costs coherence. Spend it where the work is genuinely
disjoint, and keep the default at one write lane.
