# Security Policy

## Reporting a vulnerability

Use **GitHub Security Advisories private vulnerability reporting** to
disclose security issues responsibly:

1. Open https://github.com/Synforger/agent-platform/security/advisories/new
2. Fill in the affected version + reproduction + impact estimate
3. Maintainer will acknowledge within 7 days

Do not file public Issues or PRs for security-relevant findings. Public
discussion only after a fix has shipped and end users have had time to
update.

## Supported versions

| version | supported |
|---|---|
| main (= rolling release) | ✅ active |
| forks / mirrors | ❌ out of scope |

This is a personal project; there is no enterprise LTS. Security fixes
land on `main`.

## Threat model

A command run by one person on their own Mac, with that person's rights.
It clones the repositories its manifest lists, builds them, installs
resident services under launchd and links commands into the home.

**Code that arrives later runs without being asked.** Once a machine is
switched over, `platform update` runs every 10 minutes, brings each
repository marked `auto_update` to the head of its branch, and runs what
that repository declares (environment sync, `prepare`, `verify`,
`activate`, service restarts). Whoever can write to those branches can
run code on the machine. A person who wants to decide when code moves
sets `auto_update = false` for a repository in
`config/platform/repos.toml`, or `freeze` with a reason.

**The files under `config/platform/` are trusted.** They name commands
that are run, including shell commands in a switch-over plan. Anyone who
can write them can run code as that person.

**The launcher holds the permissions.** macOS permissions given to
`agent-platform` apply to everything a service starts through it,
including a terminal and what is typed there.

## In scope

- A manifest, repository or remote input that makes a command write
  outside the platform root or the places a switch-over names
- An update taken although its declared gate did not pass
- A secret written to a log, a record or a tracked file
- A switch-over or rollback that loses or overwrites a person's files
- Dependency vulnerabilities surfaced by `task audit`

## Out of scope

- The listed tools' own behaviour (report it to the tool's repository)
- Issues in upstream dependencies that are already disclosed
  (= report those upstream; this repo will pick up the fix on next bump)
- Best-practice nudges with no concrete exploit path
- Vulnerabilities only reproducible with privileged local access
  (= `sudo` / root) — those imply the threat model has already failed

## Audit

The maintainer runs `task audit` (a personal-identifier scan where the
machine has one, `gitleaks` over the full history and `pip-audit`).

## Upstream redirect

When a vulnerability originates in a transitive dependency, the
disclosure goes to the upstream maintainer first. This repo only
contains the integration layer; the offending logic lives elsewhere
and should be patched there.
