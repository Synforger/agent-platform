# agent-platform

One folder for everything an agent works with: its tools, its body, the settings people write, the state tools keep, the references it reads, the environments tools run in, and what can be thrown away.

```
~/agent-platform/
├── manifest/     this repository: what lives where, and the `platform` command
├── tools/        the tools' repositories (cloned from repos.toml)
├── agents/       the agents' bodies
├── config/       settings people write, per tool
├── secrets/      keys, per tool (never in git)
├── state/        records tools keep and must not lose, per tool
├── references/   material agents read and can fetch again, per tool
├── envs/         each tool's environment (built by uv)
└── cache/        anything that can be deleted at any time
```

## The contract with tools

A tool given `AGENT_PLATFORM_ROOT` builds its own paths as `<root>/<role>/<tool>/` for `config`, `secrets`, `state`, `references` and `cache`. Without it the tool keeps its own defaults, so a tool works the same outside a platform.

## Files

- `layout.toml` — the top-level folders, the roles, and the entry points in the home that lead into the platform (links and commands)
- `repos.toml` — which repository sits where and which branch the running copy follows
- `services.toml` — the resident services, rendered into launchd plists

## Commands

```sh
bin/platform build              # folders, clones, environments, and the entry points staged under state/platform/staged/
bin/platform check              # what is missing or wrong in a built platform
bin/platform build --no-envs    # the same without building environments
```

`build` writes only under the platform root. The home is left as it is until a switch-over installs what is staged.

A machine whose SSH setup uses a host alias per account rewrites clone URLs in `config/platform/clone.toml`:

```toml
[[rewrite]]
from = "git@github.com:Example/"
to = "git@github-example:Example/"
```

## Tests

```sh
task ci
```
