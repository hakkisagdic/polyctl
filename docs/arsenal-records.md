# Arsenal Shared Record Contract (`arsenal-kayit/1`)

**English** | [Türkçe](arsenal-records.tr.md)

This document defines the shared glossary of the Arsenal tools, the JSONL record format (`arsenal-kayit/1`), where records are stored, the single invocation form, and the `polyctl records` validate/read commands.

Other tools do not import `polyctl` code; they write their own lines by following this document and the `src/polyctl/schemas/arsenal-kayit-1.schema.json` schema. In this contract `polyctl` stands as the observation and validation layer.

## Shared glossary

| Term | Definition |
| --- | --- |
| `item` | The identifier of a single work item in the work queue (e.g. a work card or a task number). |
| `lane` | A parallel execution lane; states in which workflow or work tree the work is progressing. |
| `run` | The identifier of a single execution or automation run. |
| `slice` | A split, verifiable delivery slice of a planned piece of work. |
| `gate` | A mandatory verification gate before progress or a commit (e.g. tests, build, review). |
| `ledger` | An append-only, integrity-preserving local event or audit ledger. |
| `quota` | The name of a usage limit, rate limit or provider quota pool. |
| `source` | The source system, repository or provider the work or the measurement came from. |
| `card` | A work card carrying a work item's acceptance criteria, status and undo step. |

## Record format (`arsenal-kayit/1`)

Each line is a single JSON object (JSONL). Unknown or inapplicable optional fields are written as `null`; fields are not omitted. Secrets (API key, token, password), message content and personal file paths (`$HOME` etc.) are never written to any field.

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `v` | `string` | Yes | Version label; the constant `"arsenal-kayit/1"`. |
| `ts` | `string` | Yes | UTC ISO 8601 timestamp, ending in `Z` (`YYYY-MM-DDTHH:MM:SSZ`). |
| `tool` | `string` | Yes | Short name of the tool writing the record (`[a-z0-9][a-z0-9._-]{0,63}`). |
| `kind` | `string` | Yes | Event type: `verify`, `review`, `commit-ok`, `commit`, `gate`, `run`, `quota`, `usage`, `measure`, `doctor`, `backup`, `release`, `alert`. |
| `ok` | `boolean \| null` | Yes | `true` if it succeeded, `false` if it failed, `null` if it is inconclusive or informational. |
| `item` | `string \| null` | No | Work item identifier (`item`). |
| `lane` | `string \| null` | No | Work lane (`lane`). |
| `run` | `string \| null` | No | Run identifier (`run`). |
| `slice` | `string \| null` | No | Slice identifier (`slice`). |
| `gate` | `string \| null` | No | Gate or profile name (`gate`). |
| `source` | `string \| null` | No | Source system name (`source`). |
| `quota` | `string \| null` | No | Quota pool or limit name (`quota`). |
| `cost_usd` | `number \| null` | No | Cost in US dollars (`>= 0`). |
| `detail` | `string \| null` | No | Short summary, at most 500 characters; contains no secret, message body or personal path. |
| `undo` | `string \| null` | No | Undo command or marker, at most 500 characters. |

An example record line follows.

```json
{"v":"arsenal-kayit/1","ts":"2026-12-05T12:00:00Z","tool":"polyctl","kind":"verify","ok":true,"item":null,"lane":null,"run":null,"slice":"S1","gate":"quick","source":null,"quota":null,"cost_usd":null,"detail":"verify profile=quick exit=0","undo":null}
```

The schema file is packaged at `src/polyctl/schemas/arsenal-kayit-1.schema.json`.

## Record location and opt-in writing

All tools write their records to this path pattern:

```text
${ARSENAL_RECORDS_DIR:-${XDG_STATE_HOME:-~/.local/state}/arsenal/records}/<tool>/<YYYY-MM-DD>.jsonl
```

- If `ARSENAL_RECORDS_DIR` is set and not empty, it is used as the root directory.
- Otherwise `$XDG_STATE_HOME/arsenal/records` is used if `XDG_STATE_HOME` is set, else `~/.local/state/arsenal/records`.
- The date (`<YYYY-MM-DD>`) is the UTC day in the record's `ts` field.

`polyctl` writes its own `verify`, `review`, `commit-ok` and `commit` outcomes with `tool:"polyctl"` **only if the records root directory already exists**. If the root directory does not exist, no file or directory is created and behaviour does not change. To undo, removing the records root directory is enough.

Optional environment variables populate context fields on records written by `polyctl` (unset or empty values are written as `null`; values pass through secret-pattern redaction and `$HOME` -> `~` substitution before length capping):

- `ARSENAL_ITEM` — populates the `item` field.
- `ARSENAL_LANE` — populates the `lane` field.
- `ARSENAL_RUN` — populates the `run` field.
- `ARSENAL_SOURCE` — populates the `source` field.

The machine event log `~/.polyctl/events.jsonl` and the project ledgers (`.polyctl/ledger/`) are not affected by this contract; their formats, chains and hook exit codes stay the same.

## Single invocation form

> **Note:** These three subcommands are the Arsenal ecosystem contract. In `polyctl` today only `polyctl mcp` is available; `where --json` and `doctor --json` are not yet implemented.

Every tool in the Arsenal ecosystem offers the same three subcommands for automation and health checks:

- `<tool> doctor --json` — reports the tool's installation, configuration and dependencies as JSON.
- `<tool> where --json` — reports the state, ledger and record paths the tool uses as JSON.
- `<tool> mcp` — starts the tool's MCP server over standard input/output.

Shared exit codes:

- `0`: clean / successful.
- `2`: usage error, invalid argument, or unreadable input/source.
- `3`: findings present / gate refusal / validation failed.

## `polyctl records` commands

Validation (`PATH` may be a file or a directory; for broken lines the file name, line number and field name are written, the line's value is never written):

```bash
polyctl records validate ~/.local/state/arsenal/records
polyctl records validate path/to/records.jsonl --json
```

`polyctl records validate` exit codes:

- `0`: every line conforms to the schema (clean).
- `3`: at least one broken line or schema finding.
- `2`: path not found, unreadable, or invalid usage.

Reading and filtering the latest records:

```bash
polyctl records tail --tool polyctl --since 2h -n 20
polyctl records tail --tool polyctl --since today --json
polyctl records tail --since 2026-12-05 -n 0 --json
```
