# How a change lands on main

A change lands as a pull request, with auto-merge on. GitHub merges it when both required checks pass on a branch
that holds the newest `main`:

| Check | What it says |
|---|---|
| `inis-test` | the whole test workflow passed (`.github/workflows/tests.yml`, last job) |
| `inis-okuma` | the change is not on hold, and a risky one was read by someone other than its writer |

Two settings make this a guarantee, and both are set outside this folder: a ruleset on `main` that requires the two
checks with "Require branches to be up to date before merging", and "Allow auto-merge". GitHub's merge queue is for
repositories an organization owns, so changes here land one at a time.

## Landing a change

```bash
gh pr merge <number> --auto --merge   # merge as soon as the checks pass
gh pr update-branch <number>          # main moved: bring it in; GitHub does not do this by itself
```

Update only the pull request that lands next. Every update runs the whole test workflow again. Do both as a person or
an app: what a workflow's own token pushes or merges starts no other workflow.

## Which changes need a reader

**Only the paths `config.json` lists land unread; every other path needs a reader.** Listed are documents and tests that
only gain lines. A listed path needs a reader too when its name or a changed line names something sensitive, when a test
loses a line or is skipped, with the label `risk-var`, from an account that is not listed, or past 150 files. A document's
text is not searched. Add a path only when it is certain that nobody has to read it.

The reader records the answer on the exact commit they read:

- a tag, `okuma/gecti/<full sha>` for a pass or `okuma/ret/<full sha>` for a failure. Then start the `inis-okuma`
  workflow with the pull request's number: no workflow of the default branch starts on a tag.
- or a commit status `okuma/<reader>`, `success` or `failure`, with the description
  `yazan=<writer>; kayit=<where the report is>`. Reader and writer have to differ.

With the repository variable `INIS_OKUMA` set to `etiket`, a pass counts only as a tag. That is worth something once a
ruleset lets one app alone create `okuma/**` tags. Until then the names are a claim: several agents share one account.
A failure counts either way and stays until a new commit. Merging `main` in cleanly keeps the reading; resolving a
conflict by hand asks for a new one.

A pass written by an app's account (`…[bot]`) does not count, because such an account opens pull requests too.

**Known gap:** anyone who can write to this repository can put a workflow on another branch that writes `inis-okuma` itself.
Closing it needs an app of its own that writes the status, and a ruleset that counts only that app's.

## When the check runs

It runs when a reader writes the status `okuma/<reader>`, and when somebody starts the workflow with the number of the
pull request. A new commit or a label starts nothing by itself: GitHub refuses `pull_request_target`, the event for
that, in public repositories. So a pull request that nobody read has no `inis-okuma` status at all, which a required
check treats as "waits"; for a change that needs no reader, start the workflow once:

```bash
gh workflow run inis-okuma.yml -f pr=<number>
```

## Holding a change

The label `inis-beklet` keeps a pull request out until it is taken off. It also holds any other
pull request opened from the same commit. The label counts from the next run on: start the workflow after setting it or
taking it off.

## Changing these rules

This folder and the workflows are themselves risky paths. The tests: `python3 -B .github/landing/test_reading.py`.
The code of a pull request, from a fork too, is never run by the `inis-okuma` workflow.
