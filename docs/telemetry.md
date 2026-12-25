# Telemetry — quota, credits and context

You should not have to open each agent's own UI to find out how much context it has left
or what a turn cost. Most of that is already on your disk; you just have to know where.

## Three sources, in order of preference

**1. Transcript-derived — free, local, always available.**
Agents write their own accounting into the session store. No API call, no credentials, no
rate limit. This is the source to exhaust first.

Verified for Kiro CLI:

```jsonc
// context window usage
{"type":"session_metadata","key":"contextUsage","value":{"usagePercentage":67.5}}

// per-turn cost, in the vendor's own unit
{"type":"usage_summary","promptTurnSummaries":[
  {"unit":"credit","usage":354.82,"usedTools":["read_file","execute_bash", …]}]}
```

Each turn writes one `usage_summary`, carrying that turn's whole cost, so a session's spend is
those records added up: the adapter declares the reading `sum` (`billing.fallback.reading`).

From those two records alone you get: context pressure, cost of the last turn, session
total, average burn per turn, and tool-call volume. In a real session that read
**355 credits for one turn with 540 tool calls** — which tells you something no
"working…" spinner ever will.

**1b. Call-return — free, and richer than a transcript.**
CLIs that answer in JSON hand you the accounting directly, per turn:

```json
"usage":{"input_tokens":21140,"output_tokens":1489,"thinking_tokens":1258,
         "cache_read_tokens":0,"total_tokens":22629}, "duration_seconds":18.8
```

Capture it when you make the call and append it to the event log. No format
archaeology, no polling, and `thinking_tokens` and `cache_read_tokens` are visible —
signals a passive transcript rarely exposes.

Watch the input side. In a verified run a two-word prompt consumed **21,140 input
tokens**: the preamble being injected before it cost three orders of magnitude more than
the request. That is a configuration problem the number makes visible immediately.

**2. CLI-derived — a subprocess, cache it.**
Cross-provider quota is [keyflip's](keyflip.md) job:

```
$ keyflip usage --providers
  Claude (Anthropic)  69%   5h   resets in 49m
  Codex CLI (OpenAI)  unknown
```

Never call this on every dashboard refresh. Cache for five minutes; quota windows move in
hours, not seconds, and a slow subprocess in the render loop makes the panel feel broken.
`polyctl` keeps a reading in `~/.polyctl/quota.json` under the command that took it, for the adapter's
`cache_seconds`, so `polyctl status`, the live panel and every watchdog cycle inside that window read
one answer instead of each starting the command again. A command that fails is not kept: the
next read asks again. The command runs without a shell when its program is on polyctl's binary
search path: PATH, then the directories tools are usually installed in. The provider window a
fan-out verdict or an account rotation checks is read from the same reading, and a rotation
drops it so the next read asks again. keyflip's budget status (`keyflip budget status --json`)
is kept in the same file for the same window.

**3. Remaining balance — we do not guess it.**
Plan balance is fetched by vendor UIs at render time and is not written to disk. Scraping
it or extrapolating from a user-entered total produces a confident number that is wrong
often enough to be worse than nothing — and you would still have to check the real UI.

So there are exactly two supported answers, and the tool says which one is active:

- **Install [keyflip](keyflip.md)** and get real per-provider quota windows
  (`Claude 69% · 5h · resets in 49m`). Recommended if you care about limits.
- **Transcript only** — context percentage, per-turn cost and burn rate, with no balance
  line at all. Zero install, entirely honest.

`polyctl` never displays an estimated remaining balance.

## Whose account

A credit account belongs to a harness, and every reading of one is the implementer's own.
`polyctl credits`, the credits section of `polyctl digest`, `polyctl handoff`, the account line of `polyctl cost`
and the watchdog's credit sampler each ask the lookup the implementer's adapter declares
(`billing.api.driver`), and the offline estimate reads only that adapter's transcripts
(`billing.fallback.transcripts`). Both are read from the adapters polyctl ships, never from a layer
an agent can write, since a lookup runs the command its adapter names. Until 2026-09-17 every
reader but `polyctl cost` read the first shipped adapter's account whatever the implementer ran, so
an implementer on a harness billed in tokens could be shown, sampled and alarmed on a credit
account it never spends.

An implementer whose adapter declares no lookup is told so where the figure would stand
("… declares none polyctl can read"), and gets no credit samples and no credits alarm. Every sample
in `.polyctl/ledger/credits.jsonl` names the account it is of and the adapter whose lookup took it.
Only that adapter's samples give the implementer its burn rate, its exhaustion projection and
the credits finding, page and line of `polyctl doctor`. A sample that names no adapter is nobody's,
and so is every sample written before samples named one.

A declared usage lookup that returns no reading is a broken check. A missing token store
or a failed request names the step to repair, without copying credentials or exception
messages into the record. The watchdog records the attempt, waits half an hour before
retrying, and doctor reports `credits-check` while that implementer is being driven
(TRIAGE-3-MEDIUM).

`polyctl cost` and `polyctl credits` compare transcript spend with the account only when its lookup
supplies `cycle_start` as epoch seconds. That share uses and names the account's cycle,
regardless of the cost report's selected window. A reset date alone does not establish its
start: the shipped lookup currently supplies no start, so no share percentage is printed.
`polyctl credits` reuses the account it already read. With `--local`, its additional estimate
names the calendar month and reports a subtotal without an account-share percentage;
daily local totals do not establish a matching account cycle (TRIAGE-1-MEDIUM).

`polyctl credits --all` reads every shipped adapter that declares a lookup, one request each, and
the local estimate where an adapter declares its transcripts; an adapter that declares neither
is named rather than shown another harness's figure or a zero (CREDITS-ALL).

## In US dollars: an estimate

`polyctl cost` counts spend in the unit the implementer's harness bills - credits, or tokens - and a
token count weighs every token alike, though Anthropic, for one, prices a cache read at a tenth of
an input token - a fortieth on Claude Fable 5.1 and Claude Mythos 5.1, and a twentieth on Claude Opus
5.5, as its pricing page's footnotes say - and an output token at five times one. `polyctl cost --usd` prices the same turns'
tokens by model and by kind, from a price table polyctl ships:

```bash
polyctl cost --usd                # the whole transcript
polyctl cost --usd --since 24h    # the turns `polyctl cost --since 24h` counts
```

```text
implementer spend in US dollars: an estimate  (list prices, not a bill; last 24h)
  claude-opus-5                                   $11.55
    input 10,000 · cache_write_5m 200,000 · cache_write_1h 400,000 · cache_read 10,000,000 · output 50,000
  claude-opus-5 at speed "fast"                  unknown  a rate the table does not price
    input 1,000 · output 90
  total (estimate)                               unknown  at least $11.55, what the rows priced add up to
  prices: table version 1; anthropic as of 2026-09-26, https://platform.claude.com/docs/en/about-claude/pricing
  unknown is never counted as zero: a model, a kind of token or a rate the table does not price
```

**Where the tokens come from.** Beside the usage `polyctl cost` already reads (`telemetry.cost`), the
implementer's adapter declares the path to the model that answered (`model`), the path to its count
of each kind of token the table prices (`tokens`), and the fields whose values say a response was
billed at list prices (`priced_when`). They are read from the same records, under the same reading
(`billing.fallback.reading`) and in the same window as `polyctl cost`, subagents included, so a response
counts once however many records repeat it. A kind may name a list of paths, and the first that
holds a count is read: Claude Code breaks its cache writes down by how long the cache lives, and a
record written without that breakdown is read as five-minute writes, the default duration.

```jsonc
// telemetry.cost of Claude Code's adapter, beside the usage it already declares
"model": "message.model",
"tokens": {
  "input": "message.usage.input_tokens",
  "cache_write_5m": ["message.usage.cache_creation.ephemeral_5m_input_tokens",
                     "message.usage.cache_creation_input_tokens"],
  "cache_write_1h": "message.usage.cache_creation.ephemeral_1h_input_tokens",
  "cache_read": "message.usage.cache_read_input_tokens",
  "output": "message.usage.output_tokens"
},
"priced_when": [
  { "field": "message.usage.speed", "values": ["standard", null] },
  { "field": "message.usage.service_tier", "values": ["standard", null] },
  { "field": "message.usage.inference_geo", "values": ["global", "not_available", null] }
]
```

**The table** is `src/polyctl/prices.json`. Each price is a vendor's published list price in US dollars
for `per_tokens` (a million) tokens of one kind `kinds` names: `input`, `cache_write_5m`,
`cache_write_1h`, `cache_read` and `output`. Each vendor says when its prices were read (`as_of`),
where (`source`) and what they do not cover (`scope`); each model lists its price for each kind, and
`ids` names the other ids a transcript may write it as, such as a dated snapshot. `version` counts
the table's changes. polyctl refuses a table holding any mistake - a negative price, a kind `kinds` does
not name, an id priced twice, a vendor without its day or its source - and then prints no figure.

```json
"claude-opus-5": { "input": 5, "cache_write_5m": 6.25, "cache_write_1h": 10, "cache_read": 0.5, "output": 25 }
```

**The label.** Every figure says it is an estimate: the heading reads *an estimate* and *list
prices, not a bill*, the total reads *total (estimate)*, and the last lines name the table's version
and, for each vendor whose prices were used, the day they were read and the page they came from. A
bill differs from it by what the table does not cover: negotiated discounts, a plan paid by
subscription rather than by the token, fast mode, the Batch API, US-only inference, Amazon Bedrock
and Google Cloud, and server tools charged per request, such as web search.

**Unknown is never zero.** A model the table does not list, a kind of token its entry gives no price
for, and a response billed at a rate `priced_when` does not list - fast mode, another service tier,
US-only inference - each make a row that reads `unknown`, and says why. The total is then unknown
too, and says what the priced rows add up to, as a floor: *at least $11.55*. A model served free - a
free tier, a local model - is priced at zero only by an entry that lists it at zero, whose `note`
says why; polyctl never reads the cost a harness writes into its own records, such as the 0.0 of a
provider that bills elsewhere. An implementer billed in credits gets no dollar figure at all: a
credit's price in dollars is its plan's, and no table here holds one.

**What the table leaves out.** It holds one price for a kind of a model, so a model whose price
depends on the length of the prompt, the hour or the kind of input is not in it and reads `unknown`: on
2026-12-25 Claude Haiku 5.5, OpenAI's GPT-6 models and DeepSeek's.

**Updating the table.** Prices change, and the table does not follow them by itself:

1. Read the vendor's pricing page, the one its `source` names.
2. Change the prices that moved, add each model the transcripts now name with the other ids it is
   written as, and set the vendor's `as_of` to the day you read the page. A new vendor needs its
   `as_of`, `source` and `scope` too.
3. Raise `version` by one.
4. Run `tests/test_usd_cost.py`: it refuses a table polyctl could not quote from, and one that leaves a
   model a shipped adapter runs by default without a price.

*In polyctl since slice USD-COST: `polyctl cost --usd` prices the implementer's tokens from src/polyctl/prices.json,
by model and kind, under the reading and in the window `polyctl cost` counts them, and labels the figure an
estimate at list prices, naming the table's version and each vendor's as-of day and source. What the
table does not price is unknown, never zero, and a model is free only where the table lists it at
zero. Claude Code's adapter declares its tokens (`telemetry.cost.model`, `tokens`, `priced_when`); a
harness billed in credits gets no dollar figure.*

## Adapter block

```jsonc
"telemetry": {
  "context": { "from": "transcript", "type": "session_metadata",
               "match": {"key": "contextUsage"}, "field": "value.usagePercentage" },
  "cost":    { "from": "transcript", "type": "usage_summary",
               "field": "promptTurnSummaries[].usage", "unit": "credit" },
  "quota":   { "from": "command", "argv": ["keyflip","usage","--providers"], "cache_seconds": 300 },
  "balance": { "from": "none", "note": "not exposed locally; never estimated" }
}
```

Every field is optional. An adapter with no telemetry block simply shows nothing — the
panel degrades, it does not break.

## Adding a new signal

1. **Find it.** Run one distinctive turn, then grep the agent's session store for a value
   you saw in its UI. Vendors almost always write more into the transcript than they
   render.
2. **Classify it.** Transcript, command, or API — that decides the cost of reading it.
3. **Declare it** in the adapter's `telemetry` block.
4. **Give it a threshold.** A number without a threshold is decoration. Context gets a bar
   that turns yellow at 70% and red at 85%; burn rate gets compared against the budget.

## One surface: `polyctl gain`

`polyctl stats` reads outcomes, `polyctl cost` reads spend and `polyctl credits` reads one account.
`polyctl gain` reads them together, with the board, the review ledger, the watchdog's own
logs and the platform runs recorded in `.polyctl/ledger/platform-runs.jsonl`, and prints a
daily spend and landing trend:

```bash
polyctl gain                     # everything recorded here
polyctl gain --since 7d --slices --sources
polyctl gain --all --json        # every registered project, one JSON document
polyctl gain --quota             # also ask the implementer's account, one request
```

Nothing in it is estimated: a count that has no store is left out, and a store that
cannot be read is named as unreadable rather than shown as zero. `--json` is the same
numbers for another program; `--sources` names the files they came from. A platform
run appears once one is recorded there, with how many commits HEAD has added since the
commit it ran at.

`polyctl evidence record` reads a lane's CI run through `gh` and writes what the run says — its
status and conclusion, the commit it ran on, its repository and its jobs — and `polyctl evidence show`
reads the newest row of each platform back with how far HEAD has moved since - or every row with
`--all` ([commands.md](commands.md)). The ledger is chained and held to this machine's checkpoint
store like `.polyctl/ledger/opt-ins.jsonl`: only the prefix this machine recorded polyctl appending counts,
a row past it - written by hand or on another machine - does not count and nothing is appended
after it, and an edited attested row cannot be read. A run that is not on this repository, not
finished, not successful, not on a commit HEAD holds as an ancestor, or more than
`evidence.max_commits_behind` commits behind HEAD never reads as green and is a finding of `polyctl
doctor --check`; a project that recorded none is not told anything, and a green rerun clears what
the run before it said.

## OTLP/JSON trace export: `polyctl export otlp`

`polyctl export otlp` reads the project's ledgers and writes one OpenTelemetry `ExportTraceServiceRequest`
document in the OTLP/JSON encoding, for a person to hand to an OpenTelemetry collector, Langfuse or
Jaeger themselves. `polyctl` sends nothing anywhere: it writes `--out <file>` or standard output, and
touches nothing in the project or in `~/.polyctl`.

```bash
polyctl export otlp                     # write one ExportTraceServiceRequest to stdout
polyctl export otlp --out traces.json   # write to a file instead
polyctl export otlp --attested          # export only checkpoint-attested rows when a ledger has no/partial checkpoint
```

**Checkpoint attestation.** The export reads only what this machine's checkpoint store records `polyctl`
committing. A ledger the store does not cover — no entry for it (moved, reset, recorded elsewhere, or
older than checkpoints), or rows past its recorded count — is refused naming the ledger and why, rather
than exported as an empty or partial document with exit 0. Passing `--attested` exports only the
checkpoint-attested rows and marks the document's `resource.attributes` with
`polyctl.export.attested_only=true`, `polyctl.export.partial` (`true` when any ledger was uncovered or truncated)
and `polyctl.export.unattested_ledgers`.

**What the export holds.** One trace per slice (its candidate) and one span per gate step the ledger
records for it — `verification`, `review`, `grant` and `commit` — with the ledger's own timestamps in
unix nanoseconds as decimal strings (`startTimeUnixNano`, `endTimeUnixNano`), integer `kind` (`1`,
`SPAN_KIND_INTERNAL`) and integer `status.code` (`1` for `STATUS_CODE_OK`, `2` for
`STATUS_CODE_ERROR`). Every `traceId` (32 lowercase hex characters) and `spanId` (16 lowercase hex
characters) is derived from the ledger records' own SHA-256 digests, so the same ledger always
exports the exact same ids. Span attributes use OTLP `AnyValue` fields (`stringValue`, `intValue` as
a decimal string, `boolValue`) and carry only:

- **Ids:** `polyctl.slice`, `polyctl.candidate`, `polyctl.verification.id`, `polyctl.review.id` (basename only),
  `polyctl.waiver.id`, `polyctl.commit.sha` and `polyctl.commit.tree`.
- **Step names:** `polyctl.step` (`verification`, `review`, `grant`, `commit`), `polyctl.verification.profile`
  and `polyctl.review.kind`.
- **Outcomes:** `polyctl.outcome` (`PASS`/`FAIL`, review verdict, `GRANTED`/`REFUSED`, `LANDED`),
  `polyctl.review.tier`, `polyctl.authorizable` and `polyctl.granted`.
- **Actors and model families:** `polyctl.implementer.actor` and `polyctl.reviewer.actor` (stable `sha256:`
  identifiers derived from the actor or route value, never the raw string), and
  `polyctl.implementer.family` and `polyctl.reviewer.family` (the adapter declaration's model family, or
  `unknown`).
- **Counts:** `polyctl.gates.count`, `polyctl.gates.passed_count`, `polyctl.gates.failed_count`,
  `polyctl.tests.pass_count`, `polyctl.tests.fail_count`, `polyctl.reviewers.count`, `polyctl.candidate.changed_count`
  and `polyctl.reasons.count`.

**What the export never holds.** Never transcript text, prompts, review prose, diffs, changed file
paths, refusal reason strings, paths under the person's home (`~` or `$HOME`) or repository root,
capability grant tokens (`C-…`), API keys, credentials or anything else `polyctl` keeps private
([privacy.md](privacy.md)).

## Thresholds that earned their place

| Signal | Warn | Act |
|---|---|---|
| Context usage | 70% | 85% — start a fresh session before quality degrades |
| Provider quota window (keyflip) | 80% | 95% — rotate the account or stop dispatching |
| Burn per turn | 2× session average | 5× — something is looping; look at the tool list |

The third one is worth the trouble. A turn that costs five times the average is almost
never five times more valuable; it is usually an agent retrying a failing command in a
loop, and the tool-call list in `usage_summary` shows you which one.

## Notices, and why they are recorded

A desktop notification reaches the human and vanishes. The architect reading the
panel — the participant who could act on a *pattern* of alerts — is then the only
one who never sees what the human was told. `polyctl notices` closes that: every alert
is written to `.polyctl/ledger/notices.jsonl` as it is raised. A scheduled doctor's exhausted-credit
notice carries the newest account sample, and a red alert's `mail:` row keeps the same
evidence; `polyctl notices <id>` shows the reading behind either row (TRIAGE-1-MEDIUM).

Alerts are rate-limited per key, default thirty minutes. The watchdog runs every
two minutes, so a guard that notified on each run would turn one ongoing condition
into thirty alerts an hour; a human who learns to swipe those away has turned the
alerting off while everyone still believes it works.

Suppressed alerts are recorded too, with `sent: false`. A long run of them is
itself the signal — it says the condition has held for a long time, which a single
delivered notification cannot express. `polyctl notices --all` shows them.

*In polyctl since slice JSON-OUTPUT: `polyctl notices --json` prints the list as one JSON document and nothing
else on stdout, `{"notices": […], "include_suppressed": false}`, newest first, `-n` and `--all`
choosing the rows as they do for the text. `polyctl notices <id> --json` prints `{"notice": {…}}`, and for
an id no notice has, `{"notice": null, "error": "…"}` with exit status 1. A notice has `id`, `at`
(epoch seconds), `title`, `msg`, `sent` (false for one the rate limit held), `key` and `evidence`
(`check` and its `samples`, each a `value`, its `source` and `at`), null where a row recorded before
polyctl kept it has none.*

## Keeping the records small

Everything here grows monotonically: the progress ledger gains a row every couple
of minutes, and one nudge log reached 295 KB overnight. Unbounded growth is how a
tool becomes the thing someone turns off.

```bash
polyctl prune                 # dry run: what would go
polyctl prune --yes           # operational records older than 7 days, logs trimmed to 64KB tails
polyctl prune --evidence --yes   # also seal the verification and authority ledgers past their bound
```

Evidence is excluded by default and takes an explicit flag. Verification records
and plan hashes are what commit authority was granted against — deleting them as
housekeeping would quietly remove the ability to answer "on what basis did this
land". Log trimming keeps the tail rather than the head, because the last turn's
output is the part anyone actually reads when diagnosing a failed nudge.

The machine's event log, `~/.polyctl/events.jsonl`, needs no pruning: it holds itself to
`retention.events_kb` as it is written ([surfaces.md](surfaces.md#the-event-log)).

Review artefacts are evidence too, and they are kept by reference. One that a grant, a
verification, the board, a waiver or a decision names, one of a slice still open or of
the candidate staged now, and one git tracks never moves. The rest leave once older than
`review.prune_after_days` (30), to `~/.polyctl/archive/<project>/` rather than away, and
`polyctl prune` says how many it kept and why; if any of those references cannot be read,
nothing moves. `polyctl doctor` names a review a grant rests on that git does not hold -
evidence on one disk is one disk failure from gone - so commit those.

Pruning validates the grant, verification, waiver and decision chains and includes
references in their sealed segments; missing archived rows stop the prune too.
Verification, waiver and decision ledgers retain support for a legacy unchained prefix.
A missing, truncated or corrupt ledger whose recorded length shows it held rows, or an
unreadable staged candidate, stops the prune. The review directory must stay inside the project with no linked component;
linked entries are skipped, and the directory and entries are checked again before
moving a file. Repair an unreadable reference or directory before retrying
(TRIAGE-3-MEDIUM).
