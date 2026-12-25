# Telegram: alerts out, decisions in

The outbound half is the obvious one. The inbound half is the reason this exists.

When the architect's quota runs out, everything stops. That happened twice in one
day on this project, and both times the state that would have unblocked it was in
a conversation nobody else could reach. A person who can write one decision from a
phone at that moment keeps the run alive.

That works because the architect role was already file-driven: a decision is a
file in `agent-mail/`. Telegram adds no new source of truth — it is a second
keyboard for the same mailbox, exactly as the MCP tools are.

## Setup

```bash
polyctl telegram setup      # the four steps, then the token, asked and not shown
polyctl telegram test       # confirms the bot reaches you
polyctl telegram install    # launchd job on macOS, systemd user service on Linux: long-polls for your replies
polyctl telegram status     # whether the poller runs
```

The bot and its allowlist serve every project on the machine, so `polyctl telegram setup` prints its steps in
the machine's `language` ([configuration.md](configuration.md)); `polyctl telegram test` sends its message in
the project's.

**You give the token, at a terminal of yours; no assistant does.** A bot token can
instruct the implementer, so it is a credential: it goes on no command line, into no
repository and into no conversation. `polyctl telegram setup` asks for it and does not show it,
asks Telegram with it which chats wrote to the bot, and takes the ids you type of the ones
the bot may take messages from. Then it writes `~/.polyctl/telegram.json` itself, readable by you
alone from the moment it exists (mode 0600). Windows keeps no file mode: there the file is as
private as `~/.polyctl`, and `polyctl telegram setup` says so ([windows.md](windows.md)).

```json
{"token": "…", "chats": ["…"]}
```

Where no terminal is attached to ask at, nothing is asked: a script names the variable that
holds the token, and each chat, `polyctl telegram setup --token-env NAME --chat ID`.

A token of another bot drops the poller's place in the messages, `~/.polyctl/telegram-offset`, which
counts the old bot's updates; the same token keeps it.

A token broken when that file was edited by hand is never sent: the poller's log says that it is no token, without
quoting it, and `polyctl telegram setup` writes it again.

The chat allowlist is not optional. An inbound channel without one is an authority
surface open to whoever finds the bot.

### The poller on macOS, Linux and Windows

On macOS the poller is a launchd job, `com.polyctl.telegram.<project>`.

On Linux it is a systemd user service, `polyctl-telegram-<project>.service` in `~/.config/systemd/user/`, and
nothing needs root. `polyctl telegram install` writes the unit, enables it, so that it starts when you log in,
and starts it. The unit runs `polyctl telegram poll` by the absolute path of the program, with the PATH the
watchdog's jobs get, and systemd starts it again ten seconds after it ends. The unit does not hold the bot's
token, which stays in `~/.polyctl/telegram.json`. The poller's output goes to
`~/.polyctl/telegram-<project>.log`, and what the poller creates only you can read (`UMask=0077`).

- Run install again after you update or move polyctl: it writes the unit anew and restarts the poller.
- When a step of systemd's fails, or the poller does not run afterwards, install says what systemd
  said, takes the service and its unit off again - an earlier install's too - and exits 1.
- `polyctl telegram status` says whether the poller is running, installed but not running, or not installed,
  or that no user systemd answers and why.
- `polyctl telegram uninstall` stops the service and removes its unit and the link that starts it at login. It
  leaves the bot's configuration and the log. `polyctl remove --yes` and `polyctl uninstall --yes` take the service
  off too.
- A user's manager runs only while that user is logged in. Install and status say so when it applies, and
  `loginctl enable-linger` keeps the poller running after you log out.

If you wrote a service of your own to run `polyctl telegram poll`, disable it before you install polyctl's: Telegram
gives a bot's messages to one poller at a time.

Where no user systemd answers - a container, WSL without systemd, a `su` or `sudo -u` shell - install
writes nothing, says why, and prints the command for another service manager to keep running.

On Windows `polyctl telegram install`, `uninstall` and `status` refuse: schedule `polyctl telegram poll` with Task
Scheduler instead.

*In polyctl since slice LEADS-SECRETS: the setup had a person put the token into a curl command line -
on Windows a PowerShell one - to read their chat id, then echo the file into `~/.polyctl` and chmod it.
The shell's history and the process list kept the token, PowerShell's history file as well, and
anyone on the machine could read the file until the chmod. polyctl asks for the token now, finds the
chats with it, and writes the file through its durable replace, 0600 from its creation; a token that
is not the shape @BotFather gives is refused before it is put into a request. `polyctl telegram install`,
`uninstall` and `status` refused on Windows alone, so on Linux install wrote into a
`~/Library/LaunchAgents` that is not there and asked for launchctl, uninstall said it had removed the
job, and status sent the person to install; from that slice they refused wherever there is no launchd.
`tests/test_leads_secrets.py`.*

*In polyctl since FAB-791: the poller as a systemd user service on Linux, where `polyctl telegram install`,
`uninstall` and `status` refused. `tests/test_linux_scheduler.py`.*

*In polyctl since slice SECRETS-2: a new token kept the old bot's offset, and the poller asked the new bot
for its updates from the old bot's number on. Telegram takes every update below the number asked from
as read, so a person's first messages to the new bot, numbered lower, were dropped unread.
`tests/test_secrets_2.py`.*

## Inbound: everything you type is urgent

A message that is not a command becomes an urgent architect message:

```
agent-mail/<ts>-human-to-<implementer>-URGENT-<slug>.md
```

Marked `## URGENT`, so it reaches the implementer through all three delivery
surfaces — printed by `polyctl lock` and `polyctl verify`, attached to every MCP tool
response, and blocking `polyctl commit-ok` until acknowledged.

A project whose `language` is `tr` names it `-ACIL-` and marks it `## ACİL`; polyctl reads both in
every project ([protocol.md](protocol.md#markers)).

The phone is answered in the project's language: the confirmation that a message was written, an
answer recorded, a decision that is not there, the list of commands. What you type is read the same
in either language - a command, `D-123 b`, `D-123 x <text>`.

It is urgent by default on purpose. Someone who reaches for a phone to type a
decision has already judged that it matters, and making them remember a marker is
how a channel stops being used.

Read-only commands answer the other question: `/status` `/board` `/credits`
`/notices` `/fleet` `/decisions`.

## Outbound: what happened, and what is being done about it

Alerts carry an audience. A human hears what only a human can fix — quota
exhausted, an agent still stuck after the backoff, a restart that failed on an
expired login. Anomalies and spin detection are the architect's business and do
not ring a desktop.

But they do reach the phone, with their **action state**, because "an anomaly was
detected" and nothing further is the half that makes someone check by hand:

```
🤖 Architect woken — handling 3 report(s) (pid 5676)
✅ Architect done — 3 report(s) closed, queue empty
```

A project whose `language` is `tr` is told `🤖 Mimar uyandırıldı — 3 rapor işleniyor (pid 5676)` and
`✅ Mimar bitirdi — 3 rapor kapandı, kuyruk boş`; a blocked report, a question and a handoff note reach
its phone in Turkish as well.

Detection alone tells you the system noticed. Detection plus disposition tells you
whether to get involved, which is the only thing the alert was for.

## Authority

A message from the phone has exactly the authority the architect has, no more. It
can decide scope, mark something urgent, update the board. It cannot push, open a
PR, bypass a hook, or close an epic — not because the prompt asks nicely, but
because nothing in `polyctl` grants those to anyone.

## When it is not configured

Nothing degrades. `telegram.send` returns 0, the desktop notification still fires,
the mailbox still works, and the file protocol is unchanged. This is an addition
for people who install it, never a dependency.

## Decisions: one tap instead of a paragraph

```bash
polyctl ask "Which OS credential store for B2?" "Keychain" "DPAPI fixture" "Defer" --slice B2
polyctl decisions            # what is open, what was answered
polyctl answer D-123 b       # from the terminal
```

The implementer poses its own through MCP (`polyctl_ask`) and reads answers with
`polyctl_decisions`. On the phone the options arrive as inline buttons; a tap answers
it. Typing `D-123 b` works too, for when the message has scrolled away, and
`D-123 x <text>` gives the free-text answer.

An answer is a key the question offers; anything else is refused, with the keys it does offer. A
question answered once keeps its answer, so a second tap is refused too: `polyctl answer D-123 a --change`
replaces it from the terminal, and the first answer stays in the decision's record beside the new one.

Free text is always the last option, appended automatically: `x) Other (free text)`, or
`x) Başka (serbest metin)` in a Turkish project, and an option labeled either way is answered in
words. Options are a convenience, never a cage: the answer that matters is often the one nobody
listed, and a form that cannot express it produces a wrong answer chosen because it was available.

The implementer does not get its own channel to a phone. It reports — `polyctl_ask`,
or `polyctl_report {kind: "blocked"}` — and delivery is decided centrally. An agent
holding its own notification pipe is a spam surface, and a channel people mute is
worse than no channel.
