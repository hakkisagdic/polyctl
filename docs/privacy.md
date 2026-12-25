# Privacy: what polyctl reads, keeps and sends

polyctl runs as you, on your machine, beside the agents it governs. What it knows it reads from files and
processes there, and what it keeps it writes there. It opens no network connection of its own
accord: each connection on this page belongs to a feature, and runs only once that feature is set
up, the account lookup by choosing an implementer whose adapter declares one and every other by a
command or a setting someone gave. There is no telemetry, no usage report, no update check and no
account.

*In polyctl since slice TRUST-HYGIENE: this page and the [security policy](../SECURITY.md). polyctl's own
repository holds no credential and no home directory of the machine it was written on, and a test
reads every tracked file to keep it so; polyctl's test suite runs with a temporary home and PATH and none
of your `POLYCTL_` variables but the two fuzz seeds, so running it reads none of your `~/.polyctl` or the files
those variables name and messages none of your channels ([SECURITY.md](../SECURITY.md#this-repository)).*

*In polyctl since slice SECURITY-DOC-ACCURACY: this page also names what the slices after TRUST-HYGIENE added: the reads
`polyctl pr watch` asks of GitHub, the requests of the tool `polyctl update` runs, the machine's event log, the
systemd units on Linux and the web view on 127.0.0.1.*

## What polyctl reads

- **The project.** Its git state, asked of git itself and never through an agent's terminal; the
  `.polyctl/` directory, the mailbox and the review artefacts; the files a gate or a review is about; and
  the agents' configuration in it (`.claude/`, `.kiro/`, `AGENTS.md`), which `polyctl doctor` reads for
  credentials and for grants that admit everything.
- **The agents' own stores, read-only.** Each adapter names where its harness keeps sessions and
  transcripts - under `~/.claude/projects/` for Claude Code, in a SQLite store for Kiro - and polyctl reads
  them to know what an agent is doing, what a turn cost and how full its context is
  ([adapters.md](adapters.md), [telemetry.md](telemetry.md)). A SQLite store is opened read-only, and polyctl
  writes to none of them.
- **The process table**, to know which agent runs in which directory, so a second writer never starts
  beside a first.
- **A harness's login, for one request.** Where the implementer's adapter declares an account lookup,
  polyctl reads the access token that harness's CLI already keeps on this machine and uses it for the
  request described under [What leaves the machine](#what-leaves-the-machine), to the endpoint the
  adapter names and no other: a redirect is said with its status, never followed with the token
  (HUNT-LEADS-SEC). A store value that is no token is read as none. The token is never written,
  logged or shown.
- **What keyflip says**, when it is installed: quota windows, budgets and which accounts exist
  (`keyflip usage --providers`, `keyflip budget status --json`, `keyflip surfaces`). keyflip never hands
  polyctl a secret ([keyflip.md](keyflip.md)).
- **A variable you name for a secret.** `polyctl telegram setup --token-env NAME` reads the bot token from
  `NAME`, `polyctl ntfy setup --topic-url <url> --token-env NAME` reads the ntfy access token from `NAME`,
  and the A2A bridge reads a header's value from the variable `${NAME}` names in
  `.polyctl/a2a-agents.json`; each goes only where it was named for, `~/.polyctl/telegram.json`,
  `~/.polyctl/ntfy.json` and that agent's requests ([mcp.md](mcp.md)).

## What polyctl writes

**In the project:**

- `.polyctl/` - the configuration, the board and backlog, the gate definitions, and the ledgers under
  `.polyctl/ledger/`: decisions, verifications, commit grants and refusals, reviews, waivers, notices and
  the mail log ([ledger.md](ledger.md)).
- `agent-mail/` - the mailbox; `polyctl init` keeps the messages out of git.
- `semantic-review/` - the review artefacts: what each reviewer answered about a candidate.
- `.polyctl-project`, the marker that enrols the project, and the git hooks polyctl installs.
- Where a person asks for it: the playbook for the agents (`polyctl skill install`), the pointer to it in
  their rules (`polyctl init --rules`), polyctl's MCP server in the file each detected agent's adapter names in
  the project (`polyctl init`, merged beside the servers already there), and the refs `refs/polyctl/backup/latest`
  and `refs/polyctl/mail` for a backup and the mail store.

A product repository commits its ledgers and reviews: they are evidence, and they travel with its
history. So what polyctl writes into a repository is scanned for credential shapes first, and a hit is
written as `[redacted:<rule>]` ([safety.md](safety.md#7b-what-polyctl-writes-is-scanned-before-it-is-written)).

**On the machine, in `~/.polyctl`, outside every repository:**

- `~/.polyctl/settings.json` and `~/.polyctl/projects.json` - the machine's settings, and the projects on it by
  name and path.
- `~/.polyctl/email.json`, `~/.polyctl/telegram.json`, `~/.polyctl/ntfy.json` and `~/.polyctl/pings.json` - the channels'
  credentials and addresses. polyctl writes all four readable by you alone (mode 0600) from the moment each
  is created, and puts a new one in place of the old one whole, so a write cut short leaves the one
  that worked; the first and the last were written in place and given their mode after, readable by
  every user of the machine meanwhile (HUNT-LEADS-SEC), and the Telegram file was one a person wrote
  with `echo` and `chmod`, the token left in their shell's history (LEADS-SECRETS). The bot token, an
  SMTP account's password and the ping address are asked at your terminal and not shown
  ([telegram.md](telegram.md), [alarms.md](alarms.md)) - and not asked at all where the terminal
  cannot hide what is typed, which Python's prompt only warned of while it read the line echoed;
  there a variable holds it (`--token-env`, `--password-env`, `--url-env`), as `--token-env` holds
  an ntfy access token - and `polyctl pings` shows of the ping address only its scheme while `polyctl ntfy status`
  shows only the server's host. Windows keeps no file mode: there the four are as private as
  `~/.polyctl`, which takes its permissions from your user profile, and polyctl says so when it saves one
  ([windows.md](windows.md)).
  `~/.polyctl/telegram-offset` is the poller's place in the messages; a new bot token drops it, as it counts
  the old bot's.
- For each project, files named after it: the watchdog's state and log and its recorded cycles
  (`~/.polyctl/watchdog-<project>.json`, `~/.polyctl/cycles-<project>.jsonl`), its heartbeat, and the logs of the
  turns it started (`~/.polyctl/nudge-<project>.log`, `~/.polyctl/escalate-<project>.log`). Those logs hold what
  the agent CLIs printed, model output included; they stay on the machine, and what a notice quotes
  from one is masked for anything shaped like a token first. In the repository's own git directory,
  `polyctl-enrolled.json` holds the project's path, that directory, and when polyctl first installed its hook or
  checked a commit there, so a branch not born yet is still known as the enrolled repository's
  ([safety](safety.md)).
- `~/.polyctl/review-requests/<project>/` - each stand-in review request polyctl writes when no reviewer can be
  reached: the prompt a person carries to a session, the candidate's diff in it, and what binds the
  answer to that candidate, kept outside the tree the implementer writes ([standin.md](standin.md)).
- `~/.polyctl/events.jsonl` - one line each time polyctl records a verification, submits a review or sees one
  end, grants commit authority, sends mail, or nudges or wakes an agent, for `polyctl events` to read; its
  oldest lines go past `retention.events_kb` ([surfaces.md](surfaces.md)).
- For the machine: the alarms (`~/.polyctl/alarms.json`), the gate lock (`~/.polyctl/gate.lock`), the quota and
  binary-version caches (`~/.polyctl/quota.json`, `~/.polyctl/binaries.json`), the ledgers' recorded lengths
  (`~/.polyctl/ledger-checkpoints.json`), pruned records under `~/.polyctl/archive/<project>/`, and the adapters
  a person adds, under `~/.polyctl/adapters/`.

**Scheduled jobs:** `polyctl watchdog install` and `polyctl telegram install` add launchd jobs on macOS, whose
files sit in `~/Library/LaunchAgents`; on Linux the watchdog, the doctor and the Telegram poller are systemd user
units, in `~/.config/systemd/user`; on Windows the watchdog is a Task Scheduler task. `polyctl uninstall` takes off
every one of them that is polyctl's ([getting-started.md](getting-started.md)).

The stores are bounded (`retention.observation_kb`, `retention.evidence_keep`, `polyctl prune`), and
`polyctl remove --yes` takes a project's state, hooks, scheduled jobs and own files in `~/.polyctl` off again,
in two steps whose dry run names each ([watchdog.md](watchdog.md)).

## What leaves the machine

Only these, each once someone has set it up; take the setup away and it stops.

| Feature | Set up with | Talks to | What goes out |
|---|---|---|---|
| E-mail, the red alarm | `polyctl email setup` | formsubmit.co, or your own SMTP server | an alarm's title and text, and the project's name ([alarms.md](alarms.md)) |
| Telegram | `polyctl telegram setup`, and `polyctl telegram install` for the poller on macOS and Linux | Telegram's bot API | which chats wrote to the bot, asked once by `polyctl telegram setup` with the token you gave it; alarms and notices, blocked reports, the questions `polyctl ask` poses, `polyctl handoff`'s summary, and the answers to `/status`, `/board`, `/credits`, `/notices`, `/fleet` and `/decisions` as those commands print them; the poller fetches the messages sent from the chats you allowed ([telegram.md](telegram.md)) |
| ntfy | `polyctl ntfy setup --topic-url <url> [--token-env NAME]` | the topic URL you give it (ntfy.sh or your own ntfy server) | one HTTP POST per watchdog alert or courtesy line to the phone (and `polyctl ntfy test`), carrying the same text Telegram gets, a `Priority` header from the alarm level (`urgent` for red, `high` for orange, `default` for the rest), and `Authorization: Bearer <token>` when an access token was set; nothing comes back in ([alarms.md](alarms.md)) |
| Dead man's switch | `polyctl pings setup` | the address you give it | one request a watchdog or doctor cycle, carrying nothing ([alarms.md](alarms.md)) |
| A backup or the mail store on a remote | `polyctl backup --to remote:<name>`, `mail.sync_repo` | GitHub, asked through your `gh` whether the repository is private, then that remote through git | the governance files, or the mail records, scanned for credentials first; nothing unless the host says the repository is private. With `mail.sync_repo` set, each `polyctl doctor` run also asks the remote how far its copy is, and GitHub whether it is still private ([recovery.md](recovery.md), [messaging.md](messaging.md)) |
| The account lookup | an implementer whose adapter declares one; Kiro's does | that harness's provider | a request for the account's usage, with the token its CLI already holds, from `polyctl credits`, `polyctl cost`, `polyctl digest`, `polyctl handoff` and the watchdog every thirty minutes; `polyctl credits --all` takes one per shipped adapter that declares one, and `polyctl credits --offline` skips it ([telemetry.md](telemetry.md)) |
| Borrowed harness content | `polyctl content add` | the source you name, through git | a fetch of the one commit it is pinned to; `polyctl content verify` reads only the files on disk |
| Pull requests | `polyctl config set pr.watch on` | GitHub, asked through your `gh` | with `pr.watch` on, a watchdog cycle reads on its own, with nobody starting it, at most every `pr.watch_minutes`: `gh pr list` for this checkout's open pull requests and `gh pr view` for each of this project's; `polyctl pr watch --once` is the same read by hand; nothing is written to GitHub ([pr.md](pr.md)) |
| Updating polyctl | `polyctl update`, which prints the command it will run and asks first | the clone's git remote, or the source of the tool that installed polyctl: Homebrew, pipx, uv or pip | that tool's own requests for the newer polyctl; polyctl adds nothing of its own ([getting-started.md](getting-started.md)) |
| A2A | `polyctl a2a serve`, `polyctl a2a-mcp serve` | 127.0.0.1 only, answering a request named for that address alone; the agents in `.polyctl/a2a-agents.json` or `~/.polyctl/a2a-agents.json` | the board, to anything on this machine; the messages you send, to the agents you registered, with the headers registered for them - a credential among them read from the variable it names ([mcp.md](mcp.md)) |

A request that carries a credential in a header - the account lookup's token, an A2A agent's headers,
ntfy's access token, the key of the API reviewer ([adapters.md](adapters.md)) - follows no redirect: it goes to the URL
that is named and no other, and an answer that sends it elsewhere is an error naming its HTTP status.
urllib followed one with every header, `Authorization` among them, to whatever host it named
(HUNT-LEADS-SEC). A token written in a URL's path - Telegram's bot token, formsubmit's alias - stays
with the host that URL names: a redirect is asked at the place it names, with nothing of the path it
left.

*In polyctl since slice TRIAGE-HIGHS: e-mail through your own SMTP server verifies the server's
certificate, and that it names the host you gave, before the account's password is sent - over
implicit TLS (port 465) as over STARTTLS. Implicit TLS took smtplib's own context, which verifies
neither, so whoever answered for the host on the way was handed the password. Every other connection
polyctl makes over HTTPS is urllib's, whose default context verifies, and nothing in polyctl builds, installs or
weakens another; `tests/test_triage_highs.py` holds both. With `--tls none` nothing is encrypted, the
password included.*

`gh` is asked only these reads - whether a repository is private, and with `pr.watch` on the open
pull requests, which a watchdog cycle reads on its own - the two refs above are all polyctl ever pushes, and polyctl never grants `push` to an agent
([safety.md](safety.md)). `polyctl watch --web` serves its pages on 127.0.0.1 alone and answers only a
request addressed to it there, so nothing of it leaves the machine, though anyone logged in to the
machine can read it ([surfaces.md](surfaces.md)). When keyflip is installed polyctl asks it for
quota windows and budgets, and what keyflip contacts to answer is keyflip's to say
([keyflip.md](keyflip.md)). The MCP server speaks to the agent that started it over stdin and stdout,
and a desktop notification or a Windows toast stays on the desktop.

## The agents polyctl starts

polyctl starts the agent CLIs a project configured - a nudge to the implementer, a wake to the architect,
a review, a bug hunt - and hands each its prompt: the nudge, the reports to read, the candidate's diff
and the files around it. Each CLI sends what it is given to its own provider, under that provider's
terms; polyctl opens no connection for it, and what a provider does with a prompt is outside what polyctl
governs ([safety.md](safety.md#9-what-this-model-does-not-cover)). The switches that spend a model's
quota, which are the ones that start these turns, are in [features.md](features.md).
