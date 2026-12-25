**English** | [Türkçe](README.tr.md)

# polyctl

**The code your AI agents commit is reviewed first, waived by a person, or flagged by polyctl.** By
default a model of another family reviews the exact change an agent staged, and a git hook refuses
anything else at `git commit`. A ledger records every decision; polyctl reviews a waived change after it
lands, and `polyctl doctor` and the watchdog flag a commit whose content no review or waiver granted.
A person can turn review off for a project, on the record, `polyctl features off review --by <name>`;
its commits then land on verification alone.

Keep the coding agents you already use: Claude Code, Codex, Kiro, Qoder, OpenCode and the others
in the table below. `polyctl` sits above them. It runs your gates on the exact change an agent staged,
has a model of another family review that change, and lets only that change commit. The hook
refuses everything else at `git commit`, and every decision goes into a ledger that shows
tampering.

polyctl 0.7.0 is built and supported on macOS; Linux runs the test suite in CI but is not a supported platform yet; on Windows 29 tests fail (WINDOWS-LANE-0.7, docs/backlog.md) and Windows waits for a later release.

## Why

- **Agents commit faster than anyone reads.** A test that passed on one tree says nothing about
  the tree that gets committed. `polyctl` grants commit authority to one exact staged tree, and its
  hook refuses any other.
- **A model reviewing its own family's work shares its blind spots.** The reviewer is of another
  model family by default, or a person you name, and it runs with tools that only read.
- **You keep your tools.** `polyctl` reads each agent's own session store and drives its command line.
  Adopting it does not mean restarting your work inside something new.

## Five minutes to the first reviewed commit

To see it first, `polyctl demo` plays one change through polyctl on a scratch project ([demo](docs/demo.md)).
The first step is `polyctl start`, the first-run wizard. The by-hand path remains `polyctl init --profile`.

```bash
pip install polyctl          # or: uv tool install polyctl
cd your-repository
polyctl start                             # asks before each step; --yes runs the steps that need no person
polyctl init --profile agy-codex          # by hand: agy (Gemini 4 Neon) implements, Codex (gpt-6.3-astra) reviews; or codex-agy, claude-codex
git add .polyctl-project .gitignore && git commit -m "adopt polyctl"
polyctl hooks install                     # from here on, only a granted candidate commits
```

Then, for every change your agent stages:

```bash
polyctl status                            # what your agents are doing, and what waits for you
polyctl verify                            # your gates, run on the staged candidate
polyctl review --author <family>          # a model of another family than its author's reviews exactly that candidate
polyctl commit-ok                         # may it land? decided from the evidence, refusals named
polyctl commit -m "feat: what changed"    # commit it, bound to that evidence by its trailers
```

[Getting started](docs/getting-started.md) goes through it step by step, and `polyctl prove` runs the
guarantees on a throwaway candidate instead of describing them. [Profiles](docs/profiles.md)
offers three cross-family presets — `agy-codex` (`antigravity` `verified: full`, Gemini 4 Neon
implementer with `codex` `verified: partial`, `gpt-6.3-astra` reviewer), `codex-agy` (`codex`
`verified: partial`, `gpt-6.3-astra` implementer with `antigravity` `verified: full` read-only
reviewer agent on Gemini 4 Neon) and `claude-codex` (`claude-code` `verified: full` implementer
with `codex` `verified: partial`, `gpt-6.3-astra` reviewer), each with a `claude-code` (`verified:
full`) architect. With one harness for every role (`--implementer claude-code`), `polyctl init` asks
for a [review tier](docs/roles.md#review-tiers): another model of the same family, labelled as
weaker independence, or a person.

`polyctl status` names the most recently active secondary project while the primary session
is slowing, stopped or idle. `polyctl doctor` reports a script selected by `POLYCTL_GIT` and
unrecognised shell hooks as possible filters; see [gates](docs/gates.md).

## How a change lands

```text
the agent edits and stages
  -> polyctl verify      your gates, run again by something with no stake in the result
  -> polyctl review      another model family reads that candidate and the code around it
  -> polyctl commit-ok   commit authority for that exact tree, granted from the evidence
  -> polyctl commit      the commit carries trailers that bind it to the grant
the pre-commit hook refuses every other commit; push is never granted
```

## What else it does

- **Watches.** `polyctl watch` is a live panel: what each agent is doing, context and cost, open
  reviews, the board, and whether an agent is *busy but producing nothing*.
- **Restarts.** A watchdog notices a turn that stopped mid-work and nudges it - never into a
  provider outage, past the round budget, or into a tree a person has taken, nor while hooks or
  instructions an agent wrote there wait for a person to read them (`polyctl harness seen`).
- **Keeps going.** A board of pre-authorised work: a slice waiting on you is parked with its
  reason, and when the queue runs dry the architect is woken to refill it.
- **Takes a job from a program.** `polyctl run --acceptance "…" "<job>"` hands the implementer one job and answers
  with an exit code and, with `--json`, one document ([slices](docs/slices.md#one-job-from-another-program)).
- **Catches up.** A review you waive is recorded, and `polyctl catchup` has a reviewer of another
  family review the landed range later.
- **Checks specs.** `polyctl spec check <slice>` checks required sections, test traces and
  external claim sources before feature or enterprise review; bugfix and poc findings warn
  ([spec format](docs/specs.md)).
- **Reviews safely.** A reviewer runs with tools that only read, and polyctl measures that per
  harness: kiro-cli ran untrusted tools all the same with no person to ask, so a Kiro reviewer
  runs as a read-only agent polyctl writes for it.

- **Sizes the process to the work.** Slice types choose gate weight: bugfix, poc, feature (default), or enterprise; lite/full still decides enforcement ([slices](docs/slices.md)).
- **Configures the machine.** `polyctl -g config [list|get|set|unset]` reads and updates machine-wide settings (`~/.polyctl/settings.json`, the same path as `--machine`), while gate, ledger and person commands refuse `-g` because they stay per project and per person.
- **Manages the project registry.** `polyctl -g projects list --json` reads `~/.polyctl/projects.json` without touching existing rows, while `add`, `state`, `tier`, `manage`, `unmanage`, `adopt`, and `forget` update projects (such as `acme-api`) atomically and record each change in `~/.polyctl/events.jsonl`.

Every command is in [docs/commands.md](docs/commands.md).

## Install

`pip install polyctl`, `uv tool install polyctl`, or
`brew install hakkisagdic/tap/polyctl`. No dependencies, by choice: polyctl watches agents on
machines it does not control, and a dependency is a thing that can be missing exactly there. With
nothing installed, the Python macOS and most Linux distributions ship runs it from a clone:

```bash
git clone https://github.com/hakkisagdic/polyctl ~/polyctl
mkdir -p ~/.local/bin && ln -s ~/polyctl/bin/polyctl ~/.local/bin/polyctl    # ~/.local/bin must be on PATH
```

A symlink, not a shell alias: neither `/bin/sh`, which runs polyctl's commit hook, nor an agent the
watchdog starts without your shell can see an alias. On **Windows**, `bin/polyctl.ps1` (`bin/pctl.ps1`) covers `status`,
`board` and `doctor` with nothing installed; for the rest,
`winget install Python.Python.3.12 && pip install polyctl` ([windows](docs/windows.md)).

Install polyctl outside the projects it governs, never into a `.venv` inside one: an agent can write there,
and Python runs a `.pth` file it leaves before polyctl starts. polyctl names such a file and `polyctl doctor` names
an installation inside the tree ([safety](docs/safety.md#what-python-runs-as-it-starts-from-inside-the-tree)).

> **Where this came from.** Extracted from a 30-epic durable-workflow product built
> over weeks by exactly this loop. Every guard in here exists because something went
> wrong first: a watchdog that started a second turn on one session and left a rename
> half-applied; fifteen agent processes accumulated in one repository; a timestamp bug
> that made live evidence look three hours stale. [`docs/lessons.md`](docs/lessons.md)
> is the list. None of it was designed in advance.

## The rules it enforces

These are not style preferences. Each one is a failure that cost real hours.

- **Whoever writes the code does not verify it, and does not decide it may land.**
- **A plan is read, never edited** — when the document a slice is judged against can be
  edited by the thing being judged, every later check is circular.
- **Pulling work is not authorising it.** A tracker item is something a person wrote,
  not a specification anyone verified. It enters the queue with a written acceptance
  boundary or it does not enter.
- **Heavy operations belong to one actor.** Gates are serialised machine-wide; N
  projects running N test suites is not N times the throughput, it is one suite that
  no longer finishes.
- **Authority lives in always-included context, never in a mailbox.** A stuck agent is
  exactly the agent not reading its mail.
- **`push` is never granted by this tool.** Nor PRs, force-pushes, or hook bypasses.

## Agent support

`polyctl` reads each agent's own session store; the adapter says where and in what shape.

| verified | adapters |
|---|---|
| **full** — every capability exercised in a production run | kiro, claude-code, antigravity |
| **partial** — reads state, some capabilities unexercised | opencode, command-code, codex, qoder, openai-api, warp |
| **documented** — written from published docs, not yet run | cursor-agent |
| **untested** — schema present, needs a first run | gemini, aider, amp, copilot, amazon-q, deepseek, ollama, droid, grok, harnessrouter, hermes, kilocode, kimi, omp, pi, pr-agent, qwen, reasonix, trae |

Warp uses `oz`; polyctl finds it in the Warp app bundle under `/Applications` or
`~/Applications` even when it is off PATH. `polyctl init --agent warp` uses the
files-only setup: no Warp MCP registration. Replies and sessions remain
unmeasured, and Warp is ineligible as a reviewer. See the [measurement](docs/audit/2026-10-15-warp-store.md).

`polyctl adapters` shows this table against what is actually installed on your machine, and
— with [keyflip](https://github.com/hakkisagdic/keyflip) — whether an account exists
even when the CLI does not. Adding one is a JSON file; see
[`docs/adapters.md`](docs/adapters.md).

The suite runs on Linux, macOS and Windows with Python 3.9 and 3.12, on hosted runners and
locally before every push ([commands](docs/commands.md#tests)).

`POLYCTL_PREPUSH_SCOPE` sets how much of it the pre-push hook of this repository runs. `full`, the default, is the
tests the pushed commits touch and then the whole suite. `affected` is the tests those commits can reach and the
critical ones, with no whole suite after them; where a selection cannot stand in for the suite, the hook says why and
runs it all. `touched`, on a branch other than main, is the critical tests and those that name what the push changes;
its pull request runs the suite. `POLYCTL_PREPUSH_ANDON` may name a JSON file whose `state` is `red` while main is broken: `affected`
then runs the whole suite too. [CONTRIBUTING.md](CONTRIBUTING.md#pre-push) has the rules.

## Documentation

**[getting started](docs/getting-started.md)** · **[commands](docs/commands.md)** ·
[protocol](docs/protocol.md) · [safety](docs/safety.md) · [threat model](docs/threat-model.md) · [roles](docs/roles.md) ·
[privacy](docs/privacy.md) · [security policy](SECURITY.md) ·
[capability matrix](docs/capability-matrix.md) ·
[architecture decisions](docs/adr/README.md) ·
[slices](docs/slices.md) · [gates](docs/gates.md) · [sources](docs/sources.md) ·
[adapters](docs/adapters.md) · [parallel](docs/parallel.md) · [cloud](docs/cloud.md) ·
[models](docs/models.md) · [telegram](docs/telegram.md) · [mcp](docs/mcp.md) · [telemetry](docs/telemetry.md) ·
[surfaces](docs/surfaces.md) · [ledger](docs/ledger.md) · [recovery](docs/recovery.md) ·
[keyflip](docs/keyflip.md) · [ide-extensions](docs/ide-extensions.md) ·
**[lessons](docs/lessons.md)**

## Status

Working today: every command in [the command list](docs/commands.md), exercised daily against a real
project. Still specification: every passage the documents mark as not built yet, read lanes,
a lane's role and the merge queue among them, and cross-project parallel *execution* (the
view exists; running several implementers at once is governed by the machine gate lock but
has not been run in anger).

What polyctl's own ledgers show about the guarantee on this repository, measured: [evidence](docs/evidence.md).

MIT.
