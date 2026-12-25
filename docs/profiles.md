# Profiles: who implements, who reviews, who judges

polyctl does not care which product plays which role; the roles are what it
enforces. A project chooses its cast in `.polyctl/config.json`, and `polyctl init
--profile` writes the three blocks so nothing has to be typed from memory.
Existing blocks are never overwritten — a project's cast is its own decision.

| profile | implementer | reviewer | architect |
|---|---|---|---|
| `agy-codex` *(default)* | `agy` (`antigravity`, verified: `full`; Gemini 4 Argon, `gemini-4-argon-high` by default; effort optional) | Codex (`codex`, verified: `partial`; `gpt-6.3-astra`, read-only sandbox) | a resumable Claude Code (`claude-code`, verified: `full`) session, woken into absence |
| `codex-agy` | Codex (`codex`, verified: `partial`; `gpt-6.3-astra` by default; effort optional) | `agy`'s read-only reviewer agent (`antigravity`, verified: `full`; Gemini 4 Argon, `gemini-4-argon-high`, `.agents/agents/{agent}.md` with read-only tools) | a resumable Claude Code (`claude-code`, verified: `full`) session, woken into absence |
| `claude-codex` | Claude Code headless (`claude -p`, `claude-code`, verified: `full`; `claude-sonnet-5` by default, one per worktree) | Codex (`codex`, verified: `partial`; `gpt-6.3-astra`, read-only sandbox) | a resumable Claude Code (`claude-code`, verified: `full`) session, woken into absence |
| custom | any adapter in `polyctl adapters` (`--implementer codex` …) | `--reviewer-model` | the same architect block |

Every preset in `profiles.json` pairs an implementer and a reviewer of different model families and
engines that work today and pass polyctl's review-time independence check (`antigravity` is `verified: full`,
`codex` is `verified: partial`, `claude-code` is `verified: full`). Setups whose reviewer cannot be used
today (such as `claude-kiro`, where Kiro no longer works on this machine's accounts) or that pair one
family with itself (`claude-claude`) are kept out of `profiles.json`.

```bash
polyctl init --profile agy-codex --effort high          # an agy (Gemini 4 Argon) implementer at high effort, reviewed by Codex (gpt-6.3-astra)
polyctl init --profile codex-agy                        # a Codex (gpt-6.3-astra) implementer, reviewed by agy's read-only reviewer agent (Gemini 4 Argon)
polyctl init --profile claude-codex                     # a Claude Code (claude-sonnet-5) implementer, reviewed by Codex (gpt-6.3-astra)
polyctl init --implementer claude-code --model claude-sonnet-5 --reviewer-model claude-opus-5 --review-tier same-family --by <name>
```

## One harness: choose a review tier

A review counts only when someone other than the author's model family reads the work, so a
project whose implementer and reviewer run on one harness chooses what stands in. `polyctl init`
refuses a same-family reviewer until it is told, and the refusal names the three choices:

- **another model family** (the default, and the strongest): a reviewer from another harness and
  provider, as `agy-codex`, `codex-agy` and `claude-codex` have. Nothing is labeled.
- **same family, labeled** (`--review-tier same-family --by <name>`): another model of the
  implementer's family reviews. It shares more of the author's blind spots than another family
  would, so every review, grant and statistic it produces says `same family: weaker
  independence`, and it holds only while the person's opt-in stands (`review.same_family`,
  recorded with their name and login). An adapter whose default and review model are the same
  one, as Codex's (`gpt-6.3-astra`) and `agy`'s are, needs `--model` or `--reviewer-model` to
  name another.
- **person review** (`--review-tier person`): no model reviews. A person reads each staged
  candidate's diff and records the verdict with `polyctl person-review --by <name>`; every such review
  is labeled `person review`.

```bash
polyctl init --implementer claude-code --review-tier same-family --by <name>   # another model of the same family, labeled
polyctl init --implementer claude-code --review-tier person                    # a person reviews each candidate
```

[Review tiers](roles.md#review-tiers) has the rule each tier is held to.

## What the blocks mean

- **implementer** — `adapter`, `session` (`auto`: discovered from the agent's own
  session store, below), `name` (the mail name), and optionally `model` and `effort`.
  The watchdog's nudge passes them through the adapter's `options` (`--model`,
  and `--effort low…max` where the adapter has one; Claude Code has no effort
  flag, so only the model applies).
- **reviewer** — its own `argv`; `polyctl commit-ok` refuses a review whose author is
  the implementer — its id is the implementer's session, or its command resumes that
  session. Another model family by default; another model of the same family only in the
  labeled same-family tier; never the same session.
- **architect** — resumable, `session: auto`, read-only tools plus `polyctl`; the
  watchdog wakes it only when nobody is at the keyboard.

## How `auto` finds a session

`auto` is resolved when polyctl loads the config, so `polyctl status`, `polyctl tail`, `polyctl cost`,
`polyctl fleet`, the nudge and the architect's wake all read the same session. A session id
written in place of `auto` is pinned and always wins.

1. **The store.** The role's adapter declares where its harness keeps sessions: Kiro's
   metadata names each session's workspace, and Claude Code keeps a directory's sessions
   under the escaped directory name. An adapter that declares no store cannot resolve
   `auto`; pin its session.
2. **A role alone in its store** takes the newest session there. With `agy-codex` or
   `codex-agy` the Claude Code store in the architect's directory holds only the
   architect's session, and with a single-store implementer its workspace store holds
   only the implementer's. A newer session is a conversation someone opened, and `auto`
   follows it.
3. **Two roles in one store.** With `claude-codex` both the implementer and the architect
   run Claude Code in the project directory, and the newest transcript is whichever wrote
   last: a wake once resumed the implementer's own session as the architect. There polyctl takes
   a session only when it can tell: a pinned id, a session it recorded, or the one session
   the other role does not hold. The implementer is resolved first and takes a lone session;
   the architect never takes the implementer's. Two sessions polyctl cannot tell apart are
   **ambiguous**: polyctl names them and refuses to guess.
4. **What is resumed.** A session found beside a role that is neither pinned nor recorded
   is read for `polyctl status` and `polyctl tail`, but neither nudged nor woken until one of the two
   is pinned. Pin one session and polyctl settles the other.
5. **What is recorded.** A session settled that way is kept in `.polyctl/sessions.json`, which
   `polyctl init` adds to `.gitignore`, so later cycles keep it while its transcript exists;
   what is recorded there is this machine's, never the repository's. A newer session in a
   shared store does not replace it: pin the new one.
6. **What a pin may be.** On a harness whose sessions polyctl reads from files, a session is pinned by its
   id, one name. An absolute path, a separator or `..` in it - or in `workspace_hash` - is **refused**:
   nothing is read or resumed by it, and `polyctl doctor`, `polyctl tail` and `polyctl status --json` say why.
   Until FAB-851 it was joined to the store's directory and could name another project's transcript.

`polyctl doctor` prints each role's session and how it was found (`pinned`, `recorded`,
`discovered`), or why there is none (`ambiguous`, `unresolved`), and `polyctl doctor --check`
names an ambiguity as a problem. Sessions polyctl starts for a reviewer or a hunter run in a
directory of their own outside the repository, so they are never a role's.

## The same rules everywhere

Whatever the cast, the playbook (`polyctl skill install`) is the same: one writer per
tree, pre-authorised slices with invariant boundaries, independent review,
commit authority granted by `polyctl commit-ok`, push by a person. Sub-agents in
worktrees — several Claude implementers under one Claude architect — are the
`claude-codex` profile (or `--implementer claude-code` with a review tier chosen), plus `polyctl fanout ok` before every fan-out.
