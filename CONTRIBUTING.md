# Contributing

Issues welcome — bug reports, feature requests, and technical-debt notes go to the templates under `.github/ISSUE_TEMPLATE/`.

Pull requests should be based on an existing issue; trivial fixes (typos, small doc tweaks) may be sent directly. Merge decisions rest with the repo owner.

By contributing you agree that your contribution is licensed under the terms in `LICENSE`.

## Pull requests

- Branch from `main` and open the pull request against `main`, the repository's one long-lived branch. Do not name a branch so that its last part is `main` or `develop` (such as `fix/main`): the commit hook refuses to commit on it.
- The maintainer squash-merges an accepted pull request. A machine that follows this repository takes the new head of `main` on its next `platform update`, so what is merged there is what runs.

## How changes are verified

- Every quality gate lives in the repository and runs locally; `task ci` is the full set. On a public repository, GitHub Actions (`.github/workflows/ci.yml`) runs the same `task ci` on every pull request, and you can run that command yourself.
- When you add a test file, add one row for it to the contract table of its area, in a repository that declares tables in `.tooling/repo/test-areas.txt`.
- A license `task gen-notices` cannot list, such as a library bundled inside a package, goes in `.tooling/repo/notice-notes.txt`, one `<package> | <note>` per line.
- To keep sections written by hand in `THIRD_PARTY_NOTICES.md`, put a line `<!-- generated:start -->` and a line `<!-- generated:end -->` in it: `task gen-notices` then writes only its table between them. Without these lines it writes the whole file.
- The files listed in `.tooling/template/paths.base.txt` come from the template, [Synforger/personal-template](https://github.com/Synforger/personal-template). Change them there (in its `_core/` folder), not in this repository. The ones this repository keeps as its own are in `.tooling/repo/template-paths.txt`, each with its reason.
- What is particular to checking this repository is written in [`docs/internals/verification.md`](docs/internals/verification.md).
