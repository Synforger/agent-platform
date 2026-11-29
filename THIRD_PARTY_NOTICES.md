# Third-Party Notices

This file enumerates every OSS dependency Synforger/agent-platform ships
against (= direct + transitive) along with each license.

## Why it ships in the repo

Package registries change license metadata on their own schedule, so a
snapshot in-tree is the stable record for downstream review. Anyone
reading the repo can confirm what they will be installing before they
install it.

## Current state

<!-- generated:start -->
This project has no run-time dependencies.
<!-- generated:end -->

This repository bundles no third-party code. pytest is a development
dependency for the tests and is not part of what a platform runs.

The programs listed under Requirements in `README.md` (such as git, uv and
Python) are installed separately and are not shipped in this tree. The
repositories `repos.toml` names are cloned by `platform build`; each
carries its own license and notices.

## Regeneration

When the dependencies change, run

```
task gen-notices
```

and commit the diff. It writes only between the two `generated` lines
above; the rest of this file is written by hand.
