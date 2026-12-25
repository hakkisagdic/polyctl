# Configuration

polyctl decides nothing on your behalf that differs between people, projects or machines.
Each such value is a setting with a default, and `polyctl config` shows and changes them:

```
polyctl config list                               # every setting: value, default, where it came from
polyctl config get round_budget
polyctl config set round_budget 3                 # this project's .polyctl/config.json
polyctl config set quota.block_percent 90 --machine   # ~/.polyctl/settings.json, for every project here
polyctl config unset round_budget
```

A **project** setting is read from the project's `.polyctl/config.json`, then from the
machine's `~/.polyctl/settings.json`, then its default. A **machine** setting governs state
every project on the machine shares - alarm episodes, provider windows, heartbeats, the
event log, where binaries are found, how busy the machine may be when a suite starts - and is
read from `~/.polyctl/settings.json` only. Both files are written whole or not at all. A dotted name
is nested in the file: `alarms.red_after_minutes` is `{"alarms": {"red_after_minutes": 60}}`.

Project writes check the final UTF-8 bytes against the reader's 1,048,576-byte limit and
64 levels of container nesting before replacing the file. An oversized or over-nested change
leaves the old file intact. For both project and machine settings (`--machine`), if replacement
succeeds but syncing the directory fails, `polyctl config` says the file changed and durability is
unconfirmed; read it and retry after fixing storage. No project opt-in is recorded on that
failure (TRIAGE-3-LOW).

A value that is set but cannot be used - text where a number belongs, a number out of
range - is passed over for the next layer, and `polyctl doctor` names it with the value polyctl
uses instead. So does a name under one of these groups that polyctl does not read, and a
machine setting written into a project.

`root` is not a setting. The project directory is the directory that holds
`.polyctl/config.json`, or the directory `-C` names. A `root` key in that file is ignored,
and `polyctl doctor` says so, without repeating a path outside the project. A secondary
project is not this key: its directory is `root` on an entry of `secondary`.

| Setting | Default | Scope | What it decides |
|---|---|---|---|
| `round_budget` | `5` | project | review rounds a slice may spend before the watchdog stops nudging and tells a person |
| `review.max_inflight` | `2` | project | submitted reviews that may run at once; a submit beyond it names what to collect |
| `review.unhandled_minutes` | `30` | project | minutes a returned review may wait uncollected before the watchdog raises it |
| `review.prune_after_days` | `30` | project | days after which polyctl prune moves a review artefact nothing rests on out of the repository |
| `review_timeout` | `900` | project | seconds one reviewer may take; never taken from the command line |
| `stall_minutes` | `60` | project | minutes a staged candidate may wait to land before throughput calls the slice stalled |
| `slice_budget_minutes` | `0` | project | minutes one run of a slice may spend before the watchdog parks it; 0 leaves it unbounded |
| `slice_budget_spend` | `0.0` | project | implementer spend, in the unit its adapter records, one run of a slice may reach before the watchdog parks it; 0 leaves it unbounded |
| `size.guideline_paths` | `5` | project | paths a candidate may change before its boundary must say why it is one slice |
| `size.guideline_product_lines` | `400` | project | product lines a candidate may change before its boundary must say why it is one slice |
| `size.refuse_product_lines` | `4000` | project | product lines above which no review is credible and polyctl review refuses before spawning |
| `size.small_overshoot_pct` | `25` | project | percent over the guideline small enough that verified code is never reshaped to meet it |
| `boundary.inline_max_chars` | `400` | project | characters of acceptance a board row may carry before its boundary belongs in a file |
| `merge.link_paths` | `['.venv', 'node_modules']` | project | untracked dependency directories a merge result borrows from the project to run its gates |
| `merge.check_days` | `7` | project | days back polyctl doctor looks for merges no passing run of their result vouches for |
| `evidence.max_commits_behind` | `100` | project | commits HEAD may move past a platform run's commit before polyctl doctor calls that platform's newest evidence stale; `0` treats any commit behind as stale |
| `mail.unseen_yellow_minutes` | `15` | project | minutes a needs-decision message may wait unseen before the architect is told |
| `mail.unseen_orange_minutes` | `60` | project | minutes unseen before a person's desktop and phone are told |
| `mail.unseen_red_minutes` | `240` | project | minutes unseen before it rings red and goes to e-mail |
| `retention.observation_kb` | `2048` | project | kilobytes an observation store (notices, progress, cycles, logs) keeps before its oldest records go |
| `retention.evidence_keep` | `500` | project | newest rows a chained evidence ledger keeps live when polyctl prune --evidence seals the rest |
| `repository.kind` | `product` | project | product: the architect does not implement beyond a named hotfix; tool: roles may rotate per slice |
| `review.lenses` | `declared` | project | declared: lenses only where a slice names them; auto: defaults from what the candidate touches; off: none |
| `review.stall_minutes` | `10` | project | minutes a reviewer may spend no CPU before it is killed as stalled, its partial answer kept; not on Windows, which has no process group to read the CPU from - the review says so, and its timeout ends a hung reviewer ([windows.md](windows.md)) |
| `review.context_bytes` | `100000` | project | bytes of commit-message claims and read-only context a review prompt may carry beside its diff, where no reviewer route holds it to one argument |
| `review.transport` | `spawn` | project | spawn: each reviewer route runs as its command; acp: a route whose adapter's ACP command was measured to hold a reviewer to reads answers through ACP, and any other is spawned with a line saying why; a change is the reviewer's, held until a person accepts it with `polyctl harness seen` ([adapters.md](adapters.md#what-a-harness-says-it-supports-asked-in-acp)) |
| `review.same_family` | `refused` | project | refused: a reviewer of the implementer's model family is refused; labeled: another model of that family may review, labeled weaker independence, once a person opts in with --by, on the record |
| `review.unstated_author` | `warn` | project | warn: a candidate with no stated author is reviewed and granted, and every surface says that its reviewer's independence is not established; refuse: it is neither, until `polyctl review --author` names who wrote it; changed with --by, on the record. The release after the one that adds it changes the default to `refuse` ([roles.md](roles.md#who-wrote-the-candidate)) |
| `review.author_families` | `none` | project | model families `polyctl review --author` may name besides those the adapters, roles and capability matrix declare; none: no other |
| `mode` | `full` | project | full: independent review, commit hooks and grant-checked `polyctl commit` enforced; lite: basic setup without enforcement (`enforcement: off - lite` — no reviewer probe, no commit hooks, `polyctl commit` refused), once a person opts in with --by, on the record ([safety.md](safety.md)) |
| `hunter.every_hours` | `24` | project | hours between bug hunts the watchdog starts, when the hunter feature is on |
| `hunter.files_per_run` | `8` | project | tracked files one hunt reads, going round the tree run by run |
| `hunter.bytes_per_run` | `60000` | project | bytes of source one hunt reads |
| `hunter.max_file_kb` | `512` | project | kilobytes of a tracked file past which no hunt reads it: a lock file, a bundle, a data set |
| `hunter.max_leads` | `5` | project | new leads one hunt may send |
| `hunter.argv` | `none` | project | the hunter's command with {prompt}, unable to write; none: no hunt runs |
| `hunter.id` | `hunter` | project | the name a hunt's runs and leads are recorded under |
| `pr.watch` | `off` | project | on: polyctl pr watch --once reads this checkout's pull requests through gh and mails the implementer what needs it; off: it reads nothing |
| `pr.watch_minutes` | `15` | project | minutes between reads of this checkout's pull requests on a watchdog cycle, when pr.watch is on; at least 5 |
| `mail.store` | `deletion` | project | deletion: handled mail is deleted; append-only: messages are kept and handling is a record |
| `mail.sync_repo` | `none` | project | the one private repository the message store is pushed to as refs/mail/<project>: a URL, a path or a remote's name, judged by the URL it pushes to; none: not synced |
| `gates.default_timeout` | `600` | project | seconds a gate may run when its own definition names no timeout, at most a week |
| `gates.coverage_min_files` | `5` | project | source files of one toolchain a top-level tree must hold before a gate must exercise it |
| `watchdog.idle_minutes` | `6.0` | project | minutes of implementer silence before the watchdog acts |
| `watchdog.max_attempts` | `3` | project | nudges without progress before a person is told the implementer is stuck |
| `watchdog.resume_gap_hours` | `2` | project | hours without a watchdog cycle after which the next one is a resume: one notice names what stands and its clocks restart |
| `watchdog.quota_retry_hours` | `5` | project | hours a slice parked on a usage limit that named no reset waits before one nudge tries again |
| `decisions.human_after_minutes` | `15` | project | minutes an open decision waits before it rings a person |
| `waivers.default_hours` | `24` | project | hours a review waiver stays open when --hours is not given |
| `waivers.max_hours` | `168` | project | the longest a review waiver may be granted for |
| `catchup.every_hours` | `0` | project | hours between catch-ups the watchdog starts; 0: never, and a person runs polyctl catchup. A scheduled catch-up spends the reviewer's quota |
| `catchup.limit` | `1` | project | reviews and gate re-runs one scheduled catch-up may start |
| `alarms.red_after_minutes` | `60` | project | minutes an orange alarm stands before it turns red and sends one e-mail |
| `fanout.max_agents` | `12` | project | the most agents one fan-out may start |
| `fanout.per_agent_tokens` | `50000` | project | the token budget each fanned-out agent is given |
| `fanout.window_reserve_pct` | `30` | project | percent of the provider window a fan-out must leave unused |
| `implementer.name` | `none` | project | the implementer's name in mail file names; none: its adapter's actor name |
| `architect.name` | `architect` | project | the architect's name in mail file names: its role's, never a model's (#72) |
| `language` | `en` | project | en: the files polyctl init writes and the markers polyctl writes into mail are English; tr: Turkish. The markers of both are read in every project |
| `lane.link_paths` | `none` | project | paths polyctl lane start links into a new lane from the main checkout, such as untracked dependency directories; none: nothing is linked |
| `lane.env` | `none` | project | NAME=value lines polyctl lane start writes into a new lane's lane.env_file and gives its post-create command; {item}, {lane} and {path} stand for the lane's own |
| `lane.env_file` | `.env` | project | the file at the top of a new lane that lane.env is written to; never one the lane already has |
| `lane.post_create` | `none` | project | the command a new lane runs before it is reported ready, as an argument list and never shell text; {item}, {lane} and {path} stand for the lane's own; none: nothing runs |
| `lane.post_create_timeout` | `600` | project | seconds a new lane's post-create command may run before the lane is reported not ready |
| `limits.max_write_lanes` | `2` | project | lanes polyctl lane start makes in this checkout, in any state, before it refuses another until one is removed |
| `keyflip.rotation` | `off` | machine | on: before an actor starts on a spent window, keyflip rotates the machine's account; off: never |
| `alarms.red_repeat_hours` | `6` | machine | hours before a red alarm that still stands e-mails again |
| `alarms.reset_after_hours` | `2` | machine | hours of quiet after which an alarm episode is over |
| `quota.block_percent` | `97` | machine | a provider window used at or above this percent stops a wake or a nudge |
| `architect.quota_window_hours` | `5` | machine | the architect's usage window, unless its limit names a week or a month; a reset named further away is not the one meant |
| `heartbeat.retired_days` | `7` | machine | days of watchdog silence after which a project counts as retired, not dead |
| `fleet.window_reserve_pct` | `20` | machine | percent of the machine's provider window kept free before a report wake |
| `limits.refuse_above_swapins_per_sec` | `1500` | machine | swap-ins a second - the lower median of four one-second samples - above which a gate run and polyctl lock wait for the machine, then refuse, and a lane start refuses; swap used is never read |
| `limits.refuse_below_free_memory_pct` | `15` | machine | percent of memory free - memory_pressure's figure on macOS, MemAvailable on Linux - below which a gate run and polyctl lock wait for the machine, then refuse, and a lane start refuses; 0: never |
| `limits.refuse_below_free_disk_gib` | `8` | machine | GiB free on the volume that holds the home, never /, below which a gate run and polyctl lock wait for the machine, then refuse, and a lane start refuses; 0: never |
| `binaries.extra_dirs` | `none` | machine | directories searched for agent binaries after PATH, before the usual install locations; a relative one is not searched |
| `watchdog.bypass_adapters` | `none` | machine | adapters whose implementer the watchdog may nudge with the flag that turns off their own sandbox; none: such a nudge is refused |
| `review.api_providers` | `none` | machine | OpenAI-compatible providers the API reviewer may ask, each `<word> <base URL> <variable holding its key, or file:<path> of a 0600 file>`; a reviewer names one as `<word>/<model>`; none: no provider |
| `filters.probe_programs` | `['rtk']` | machine | programs polyctl doctor may run as a user-level shell-command filter hook, to prove it leaves measurements alone |
| `hooks.probe_timeout_seconds` | `60` | machine | seconds Git may take to run polyctl's pre-commit hook on the synthetic candidate that proves it is installed |
| `filters.probe_timeout_seconds` | `5` | machine | seconds a probed filter hook may take to answer for one measurement command before polyctl stops asking it |
| `retention.events_kb` | `2048` | machine | kilobytes the machine's event log, ~/.polyctl/events.jsonl, keeps before its oldest lines go |

The scheduled watchdog reads `watchdog.idle_minutes` when it is installed; run
`polyctl watchdog install` again after changing it. Everything else is read when it is used.

`language` decides the words polyctl writes into a repository: the files `polyctl init` writes - the
authority, board and backlog under `.polyctl/` and `agent-mail/README.md` - and the markers polyctl writes
into mail, such as `## URGENT` and `## DECISION REQUIRED` in English and `## ACİL` and
`## KARAR GEREKLİ` in Turkish ([protocol.md](protocol.md#markers) lists them all).

It decides what polyctl writes for a person as well: `polyctl digest`, the note `polyctl handoff` writes and sends,
the notes `polyctl decide` and `polyctl hold release --note` leave, a decision's free-text option, the watchdog's
lines to the phone, its architect-at-quota, parked-on-quota and failed-wake alarms, the lines a red
alarm's mail adds, and every reply the phone is sent. `polyctl email setup` and `polyctl telegram setup` set up a
channel the whole machine shares and print their steps in the machine's choice. What a person types on
the phone - a command, an answer - is read the same in either language, and an alarm is keyed the same
in both, so a change of language rings no standing alarm again.

```
polyctl config set language tr --machine          # every project on this machine that sets none
polyctl config set language tr                    # one project, in the .polyctl/config.json polyctl init wrote
polyctl init --language tr                        # a new project, before init writes a file
```

`polyctl init` writes its files in the language in force when it runs, and a project has no config of
its own until then: `polyctl init --language tr` sets the project's choice in the config it writes, before
any other file, and a machine's choice set first serves as well.
`polyctl init` keeps every file and role block that exists (adding only role blocks a profile or flag
names that `.polyctl/config.json` lacks, and saying which it kept and which it added), so a project keeps
the files it was given, and a
change of language changes what polyctl writes from then on. The markers of both languages are read in
every project whatever it chose: mail written before a change, or by an agent following an older
playbook, is still found, surfaced and escalated.

`language` decides the instructions polyctl gives agents as well: the reviewer's prompt, the headings it
asks for and the markers between its parts, a stand-in review request, the bug hunter's prompt, and
the watchdog's nudge, wake and refill. A project that chose Turkish is given the Turkish texts it
always was, byte for byte, and what polyctl reads back from an answer - a verdict with its counts and
findings, a lead, a nonce - is spelled the same in both ([pipeline.md](pipeline.md)).

`review.context_bytes` is what a waived range's commit messages and a test-only candidate's
read-only context share in a review prompt, and they never take more than the 400 KB diff budget
leaves beside the diff. A prompt so bounded costs at most what a largest diff does, some 100 to 130
thousand tokens, which leaves a 200-thousand-token window room for the harness's own instructions and
the answer. 100000 is the context a review could already carry on its own; the claims share it rather
than add to it, so no call asks more of a reviewer's window than one did before, and a sectioned review
pays it once per question. Every route of the reviewer chain is handed the same prompt, built to the
least a route that may run can carry. A route whose command would not fit with the claims and context
and whose adapter declares no other channel for its prompt - and on Windows any route that takes its
prompt in its argument - holds them to one argument's worth: 120 KB with the diff, 30 KB on Windows
([adapters.md](adapters.md)).

The `lane.*` settings prepare each worktree `polyctl lane start` makes ([parallel.md](parallel.md)), in
this order: `lane.link_paths` are linked from the main checkout, `lane.env` is written into
`lane.env_file`, and `lane.post_create` runs in the lane with those variables, what it prints kept
in `.polyctl/lanes/<lane>.log`. A lane is reported ready only when every step passed, and a `lane.*` value
polyctl cannot use - one string where a list belongs, `"npm ci"` for `["npm", "ci"]` - refuses the start
before anything is made. A list is set with commas - `polyctl config set lane.post_create npm,ci` - and a
word that holds a comma is written into `.polyctl/config.json` itself. `lane.post_create` runs what the
project's own config names, as a gate in `.polyctl/gates.json` does, so read it before starting a lane in
a project someone else set up.

The two filter settings are machine settings on purpose: they decide which programs
`polyctl doctor` may run, unattended, and a project's own files are writable by the agents it
governs ([gates.md](gates.md#a-filters-exclusions-are-proved-not-trusted)).

The three limits that hold the machine are machine settings for the same reason: a gate run,
`polyctl lock` and a lane start read memory, paging and disk before they start, no flag skips the
reading, and a value written into a project's `.polyctl/config.json` is not used
([gates.md](gates.md#serialisation-and-machine-pressure)). A person who wants a limit looser,
or none at all - a ceiling no machine reaches, a floor of 0 - changes it for the machine:

```
polyctl config set limits.refuse_above_swapins_per_sec 3000 --machine
polyctl config set limits.refuse_below_free_disk_gib 4 --machine
```

`limits.max_write_lanes` is the project's own: how many lanes `polyctl lane start` keeps in one
checkout, a failed one among them until `polyctl lane remove` retires it ([parallel.md](parallel.md)).

`slice_budget_minutes` and `slice_budget_spend` take the tightest positive cap across the working
`.polyctl/config.json`, committed `HEAD:.polyctl/config.json` (a git read that fails reads as no committed
cap), and `~/.polyctl/settings.json` ([watchdog.md](watchdog.md#a-slice-past-its-budget)): a person
widens a cap, or switches it off with `0`, where it is set. A cap the implementer cannot move is
the machine settings' cap (`--machine`, outside the tree). As a known limit, a cap set only in an
uncommitted `.polyctl/config.json` can be widened or zeroed in the working tree, and a cap committed in
`.polyctl/config.json` counts while `HEAD` shows it and is no guard against an implementer that moves
`HEAD` or breaks the git read.

`review.same_family` weakens a guarantee, so it is a person's act on one project, on the
record, as a waiver is. `polyctl config set review.same_family labeled --by <name>` (and `unset`)
needs `--by` naming a person, never an agent or a role, refuses `--machine`, and appends the
name, the login and whether a terminal was attached to `.polyctl/ledger/opt-ins.jsonl`. The
setting is in force only while the project's own `.polyctl/config.json` reads `labeled` and the
newest record says the same: a value written into the file by hand - which an agent that edits
files can do - or into the machine's settings is not, and `polyctl doctor` names it. A record is one
polyctl appended on this machine, as its checkpoint store shows: a row written into the ledger by hand
is nobody's, and polyctl appends nothing after one. What each value
means is in [review tiers](roles.md#review-tiers); `polyctl init --review-tier same-family --by <name>`
opts a new project in.

`review.unstated_author` is recorded in the same way, and only loosening it waits for the record:
`refuse` is in force as soon as the file reads it, it stays in force after the file is edited until a person
records `polyctl config set review.unstated_author warn --by <name>`, and once the default is `refuse` a `warn`
no person recorded is not in force. A value it does not take, such as `Refuse` or `true`, counts as `refuse`, and
`polyctl doctor` names it.

`mode` (`full` or `lite`) is a project setting recorded in the same way, switched with `polyctl mode`
(`polyctl config set` and `unset` refuse `mode` and name `polyctl mode lite --by <name>` / `polyctl mode full`).
Switching a project to `lite` weakens enforcement, so `polyctl mode lite --by <name>` requires `--by`
naming a person, never an agent or a role, removes polyctl's own installed hooks, and records the opt-in
in `.polyctl/ledger/opt-ins.jsonl`. A `"mode": "lite"` written into `.polyctl/config.json` without a matching
opt-in record stays in `full` mode and is named by `polyctl doctor`, `polyctl status` and `polyctl mode show`; if
the config leaves `lite` while the newest attested `mode` row is `lite`, reading the mode appends
an attested `full` row by `polyctl` so writing `"mode": "lite"` back later stays `full` until a person
records `polyctl mode lite --by <name>` again. `polyctl mode full` checks what `full` needs - a reviewer
route that passes the independence check and probe (or the `person` review tier), and a `pre-commit`
commit hook that can be installed or kept current and passes the execution probe (never refusing for a
`pre-push` hook: a `pre-push` tracked in the tree `core.hooksPath` names is left untouched as the
repository's own with the push guard reported as off in dim text, any other non-polyctl `pre-push` is left
in place and reported in yellow as `"polyctl's pre-push was replaced: the push guard is off"` when polyctl's
enrollment or install manifest records that polyctl installed a `pre-push` at that path or as `"a pre-push
polyctl did not install: the push guard is off"` with how to move it aside and run `polyctl hooks install`,
and an eligible `pre-push` that could not be installed is reported in yellow with why; shared, external or
global hook directories still require `--allow-shared-hooks`) - records `full` before writing the config, and
refuses, naming what is missing, rather than half-switching; `polyctl mode show` prints the mode and what
each mode does and does not protect ([safety.md](safety.md)). When `polyctl mode lite --by <name>` is
recorded, it also records the `HEAD` it was set at; while in `lite` mode `polyctl mode show` reports how
many commits are in the lite window so far (from that `HEAD` exclusive to the current `HEAD` inclusive,
first-parent order). When returning to `full`, `polyctl mode full --by <name>` accepts `--review-lite all`,
`--review-lite <sha>` (comma-separated commits from the window), or `--review-lite none` (with none of
them, it prints the window and how to choose and switches with nothing reviewed, as `none` does, and
`polyctl mode full --plan` previews the window and choices without writing). Each selected commit is
reviewed against its commit message (by another model family than the one that wrote it when known, else
the project's reviewer table), queueing one fix item per commit with findings on `.polyctl/board.md` and
mailing the implementer, or leaving the commit `pending` (exit 3) for `polyctl catchup` when the reviewer
cannot review; unselected window commits are recorded as `accepted-unreviewed` by the person who ran the
switch (`"accepted unreviewed at the lite-to-full switch"`), and `polyctl status` and the MCP status show
the counts (`reviewed-clean`, `reviewed-with-findings`, `pending`, `accepted-unreviewed`) until none is
pending or open.

An implementer whose tool grant admits `polyctl config set` or `polyctl config unset` could lengthen or shorten what
governs its own review, and `polyctl doctor` names such a grant even when it fixes a value or includes
`--machine`. The machine's `implementer` and `architect` objects are settings groups: their `name`
keys are recognized, and unknown keys are named. Project role objects also hold adapter and command
fields, which are not settings. Credentials - the e-mail relay
token, the Telegram bot token - are not settings; they stay in their own files under
`~/.polyctl`, outside any repository.
