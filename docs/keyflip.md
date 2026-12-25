# Composing with keyflip

[keyflip](https://github.com/hakkisagdic/keyflip) and polyctl solve adjacent
problems and are designed to compose. Holding the boundary below keeps both tools small.

## The boundary

| Question | Owner |
|---|---|
| *Which account / provider does this agent run as?* | keyflip |
| *Is there quota left? Should I rotate accounts?* | keyflip |
| *Which machines do I own, and how do commands reach them securely?* | keyflip |
| *How does project memory move when a project changes tool?* | keyflip (`handoff`, `ctxsync`) |
| *What is the agent doing right now?* | polyctl |
| *Is the work finished, and is it actually good?* | polyctl |
| *May it commit? May it push?* | polyctl |
| *How do two agents coordinate on one task over time?* | polyctl |
| *When should the agent be nudged, and is it safe to inject now?* | polyctl |

Put simply: **keyflip owns identity, quota and transport. polyctl owns work,
quality and authority.** keyflip moves the agent; polyctl decides what the
agent should do and whether the result may land.

Two pairs look similar but are not:

- `keyflip handoff` is a **one-shot migration** — "this project is moving from Kiro to
  Cursor, here is a continue-prompt". polyctl runs a **continuous loop**
  between an architect and an implementer that both stay in place.
- `keyflip swarm run` is **transport** — deliver an argv array to my enrolled machines,
  origin-authenticated and replay-guarded. polyctl decides **what** that argv
  should be and **verifies** what came back.

## Integration point 1 — remote implementers (fleet transport)

Run the implementer on another machine while the architect stays local. Not built yet: this
integration is the design.

<!-- not built: fleet transport is a design; polyctl has no resume command -->
- The mailbox directory is placed inside keyflip's encrypted fleet rendezvous, so
  messages ride the existing origin-authenticated, replay-guarded bus.
- `polyctl resume --machine <name>` delegates to `keyflip swarm run` with the adapter's argv
  array (no shell string — nothing to inject into).
- Consent gating stays keyflip's: exec requires explicit `--allow-exec` trust per machine.

polyctl adds **no** new crypto, no new transport and no new trust store.

## Integration point 2 — quota-aware driving

The single most common cause of a stalled implementer is an exhausted account, and it
looks exactly like "the agent went quiet".

Before every nudge, the driver can ask keyflip:

```bash
keyflip usage --providers        # remaining quota across Claude / Codex / Gemini / Cursor / Copilot
keyflip next --strategy best     # rotate to the account with the most headroom
```

Policy: if the implementer's account is exhausted → rotate → then nudge. If no account
has headroom → do not nudge; surface it to the human instead of burning turns.

What polyctl does, with `keyflip.rotation` set to `on` on the machine: before it starts any actor on a
provider keyflip manages - a reviewer route, an architect wake or refill, an implementer nudge -
it reads that provider's window, and when it is at `quota.block_percent` it runs `keyflip next
--strategy best` and reads again. A rotation is machine-wide and in place, so rotations run
one at a time under a machine lock, and a window another actor already rotated is not rotated
twice. If no account has headroom afterwards, the actor is not started: a reviewer route
records a quota failure and the next route is tried, a wake tells a person. With rotation
`off`, the default, polyctl never switches an account; `reviewer.fallbacks` stays the manual escape
hatch for a machine without keyflip. Kiro's credits are not a keyflip account and are not
rotated.

## Integration point 3 — which tools are actually usable here

`keyflip surfaces` reports, per tool, whether an authenticated account exists —
without ever reading the secret. Combined with a plain `which`, that answers the
question an adapter registry cannot answer on its own:

```
adapter         verified    on this machine
antigravity     full        installed
copilot         untested    account, no CLI
opencode        partial     installed + account
```

"Account, no CLI" is the useful cell: the credential is already there, so the tool
is one install away from being usable. Without keyflip, `polyctl` could only report
whether a binary exists.

## Integration point 4 — budgets instead of invented thresholds

The watchdog needs to know whether spending a turn is allowed. Its own answer was
a guessed "97% of the window", which is a number nobody chose. keyflip enforces
per-account 5h/7d budgets the user actually set:

```bash
keyflip budget set <account> --5h 80 --7d 90
```

When a budget exists, `polyctl` defers to it and stops inventing thresholds. When none
exists, it falls back to reading the raw window. A policy someone chose beats a
constant a script made up.

`polyctl` reads `keyflip budget status --json`, without a shell, and keeps the answer for the
quota reading's window. A breached budget stops the turn: keyflip marks the alert of a window
at or over its limit `breached`, and since the document does not say which account is active,
a breach on any account counts. A budget with no breach is headroom, whatever the raw window
says. When keyflip is absent, fails or writes no document, the window decides.

## Integration point 5 — quota notifications at the source

keyflip already emits `quota`, `switch` and `fleet-reply` events to desktop or a
webhook. Turning them on means quota trouble reaches the human from the component
that actually knows about it, rather than through a second detector in `polyctl`:

```bash
keyflip notify set --desktop --events quota,switch
```

On macOS polyctl's own desktop alarms go through keyflip's app too, with `keyflip notify send`
([alarms.md](alarms.md#channels)).

## Integration point 6 — adapter discovery

`keyflip agents` already enumerates other tools' memory and config locations
(Cursor, Gemini, Codex …). That inventory seeds the adapter registry instead of
hard-coding paths per machine.

## What polyctl must never reimplement

Account capture or switching, credential storage, encrypted sync, provider routing,
cross-machine key exchange, cost/budget accounting. If you need one of those, call
keyflip — or do without.

## Using them separately

Neither tool requires the other. polyctl works fine on a single machine with
one account; keyflip works fine without any orchestration. The integration is opt-in: with
keyflip installed polyctl reads its usage windows, budgets and surfaces, and it switches an account
only after `polyctl config set keyflip.rotation on --machine`.

## Integration point 7 — MCP server definitions

Once the architect pulls work from Linear, Jira or GitHub, every project and every
agent surface needs those MCP servers configured. Done per tool, that is a config
sprawl problem, and it is a *credential* problem — which puts it on keyflip's side
of the boundary, not this one.

keyflip already carries the mechanism:

```bash
keyflip mcpreg set linear --command … --args … --env …   # define once
keyflip mcpreg enable linear --surface claude-code       # turn on per surface
keyflip mcpreg list
```

`polyctl` therefore names a server and nothing else — `"server": "linear"` in
`.polyctl/sources.json`. It stores no endpoint, no token, no command line. If the
server is not enabled on the surface the architect runs on, the pull simply finds
no tool, which is the correct failure: visible, and fixed in one place.

Two gaps worth closing on the keyflip side rather than working around here: the
registry is currently empty on this machine (the mechanism exists, unused), and
`enable` targets only `claude-code` and `claude-desktop` — Kiro, Cursor, Codex and
opencode are not yet surfaces.
