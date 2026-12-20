# GitHub Actions policy

Distributed by the template: change it in the template repository.

Two-tier policy, one implementation:

- **The local gate suite is the source of truth.** Every check (lint,
  tests, docs freshness, version drift, audits) lives in the Taskfile +
  `.tooling/` and runs offline. Nothing is implemented inside a
  workflow file.
- **`ci.yml` is a thin trigger, not a second implementation.** On pull
  requests it runs the exact same `task ci` the maintainer runs
  locally, so external contributors get a status check without owning
  any of the guard machinery.
- **Visibility guard:** every workflow starts with
  `if: ${{ !github.event.repository.private }}`. Runner minutes are
  free on public repositories; on a private repository the workflow
  refuses to run, so it can never consume the plan's minute quota.
  While a repo is private (including a repo that will go public
  later), the trigger is the maintainer's discipline instead: run
  `task ci` before every merge.

## What is enabled

- `ci.yml` — on pull requests and on pushes to the repository's `base_branch`, public repos only, as one job (`gates`, or N jobs of it). A push
  runs `task ci` with only the tests the push's changes need, or, when the repository chose
  `ci_push_select: all`, with `TEST_SELECT=all`, so every test runs after each merge. A run started by hand
  (`workflow_dispatch`) runs every test (see "Running only the tests a change needs" in `CONTRIBUTING.md`):
  - The repository's choices in `.tooling/repo/repo-choices.yaml` are written into `ci.yml` by `task template:sync`,
    into the lines that end with `# choice: <key>`: `ci_runner`, the label of the runner of the gates,
    `base_branch`, the branch a push runs on, `ci_shards`, the count of gate jobs, and `ci_push_select`, what a push
    selects (`all` or `diff`). `runs-on`, the matrix and the `if` of a job are decided before a job starts, so no
    job can read the file; writing the values in costs the run no job of its own. Without the file or a line they are
    `ubuntu-latest`, `develop`, 1 and `diff`; a value that is not one runner label, one branch name, a count from 1
    to 20 or one of the two selections stops the sync, and the drift check is red while `ci.yml` does not hold the
    values of the choices file.
  - `gates` (on that runner): checkout, go-task (a pinned release, verified
    by checksum, for Linux and macOS on x64 and arm64), this repository's
    setup action (`.github/actions/setup/action.yml`), the template drift
    check, then `task ci`. Tools and dependencies a repository needs go into
    the setup action, which is the repository's own file.

Version bumps happen locally via `task version:bump`.

## Local-only by design

| Concern             | Where it runs                                                        |
|---------------------|----------------------------------------------------------------------|
| Anonymity / identity | guard-dispatcher hooks (pre-commit / commit-msg / pre-push) + `task audit:deep` |
| Dependency audit    | `task audit` (aggregate, on demand / scheduled)                      |
| Version bump        | `task version:bump`                                                  |
| Release packaging   | `task release:cut`                                                   |
| Pre-publication gate | `task publish:check` (full-history audits before flipping private -> public) |

## Why the anonymity scan can never move to CI

CI runs **after** push — for an identity leak that is already too
late, because the diff is public the moment it lands. Additionally the
word list is private operator data and is never committed, so CI has
nothing meaningful to scan against. The pre-push dispatcher deep-scans
the outgoing range before anything crosses the boundary.

## Adding more workflows

Keep the invariant: a workflow may only *invoke* `task` verbs that
also run locally. The moment a check exists only in CI, the local
suite stops being the source of truth and the repo stops working
offline.
