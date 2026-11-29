# How this repository is verified

`task ci` is the full gate suite (see `CONTRIBUTING.md`). The part of it that belongs to this repository is
`task test`: the tests under `tests/`, run on made-up manifests, remotes, homes and platform roots in temporary
folders, with a stand-in for `launchctl`. They need macOS with the Xcode command line tools, since they compile
and sign the launcher with `clang` and `codesign`. A run takes about two minutes.

What it does not cover, and how to check it:

- **A real switch-over.** No test loads a service into the user's launchd domain or changes a real home. See what a
  switch-over would do with `bin/platform cutover --plan`, and read `bin/platform check` after one.
- **The repositories a build clones.** The tests clone repositories they make up. To try the real list without
  touching the platform in use, give the command a scratch root and home:
  `bin/platform --root <folder> --home <folder> build --no-envs`.
- **macOS permissions.** Which name macOS asks under, and whether a grant survives an update, can only be seen in
  System Settings on a real machine.
