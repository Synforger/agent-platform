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
- `repos.toml` — which repository sits where, which branch the running copy follows, and which template it was made from
- `services.toml` — the resident services, rendered into launchd plists

## Commands

```sh
bin/platform build              # folders, clones, environments, and the entry points staged under state/platform/staged/
bin/platform check              # what is missing or wrong in a built platform
bin/platform build --no-envs    # the same without building environments
bin/platform cutover            # switch this machine over to the built platform (run it again to resume)
bin/platform rollback           # undo every switch-over step done so far
bin/platform update             # bring each auto-updated checkout to its branch's head, with what the change needs
```

`build` writes only under the platform root. The home is left as it is until a switch-over installs what is staged.

## Switching a machine over

A machine that already runs the tools and agents from their old places switches over with `platform cutover`. What to move, copy and rewrite on that machine is listed in `config/platform/cutover.toml`; `platform cutover --plan` prints every step. Every step records how to undo it, so a switch-over that stops resumes where it stopped, and `platform rollback` puts the home back.

When a checkout that Claude Code runs in moves (a `[[move]]`), the switch-over also brings Claude Code's view of it along, for every config folder named in `claude_config_dirs`:

```toml
claude_config_dirs = ["~/.claude"]
```

- the conversation folders under `<config folder>/projects/` are renamed to the new path
- what Claude Code kept about the old path (whether it trusts the folder, its allowed tools) is copied to the new path, so a session started there does not stop at the question whether to trust the folder

After a switch-over, `platform check` also names a moved checkout that a config folder trusted at the old path and does not trust at the new one, and a service the switch-over started that is not loaded, not running, or keeps exiting and starting again, with the log to read. It also names a link or command in the home that does not lead where the build staged it, such as one still pointing at a checkout's old place.

The guard's entry points in the home (`~/.git-hooks/` and `~/.local/bin/gh`) are not in `layout.toml`. The guard's own `scripts/bootstrap-machine.sh` writes them, and a machine's switch-over runs it once the guard's repository is in place, so the guard can rearrange its files without the manifest falling behind.

A service or command of a tool with an environment runs that environment's own entry point, written `{env}/bin/<entry point>` in `services.toml`, and gets no `UV_PROJECT_ENVIRONMENT`. `uv run` would need that variable to find the environment, and every process the service starts, such as a terminal, would inherit it and point its own `uv run` at the service's environment. `build` refuses a service of such a tool that starts from `{uv}`. When a tool's dependencies change, run `build` again before restarting its service: the environment is synced there, not at start.

A machine whose SSH setup uses a host alias per account rewrites clone URLs in `config/platform/clone.toml`:

```toml
[[rewrite]]
from = "git@github.com:Example/"
to = "git@github-example:Example/"
```

A machine's own repositories go in `config/platform/repos.toml` in the same form. An entry named like a product repository adds to it instead, e.g. the optional dependency groups that machine's environment needs:

```toml
[[repo]]
name = "claude-pwa-client"
extras = ["voice-call"]
```

A machine's own services go in `config/platform/services.toml` in the same form. One that already runs a product tool under its own label and port names the product service it stands in for, and the product one is left out on that machine. Nothing of the product's entry is carried over: the machine's entry declares every field itself, so a field later added to or changed in the product's entry (such as `process_type`) reaches that machine only when its own entry is changed as well:

```toml
[[service]]
label = "com.example.client"
replaces = "com.claudepwa.backend"
...
```

A service run every so many seconds sets `interval` (launchd's `StartInterval`; it also runs once when loaded). `build` makes the folders a service runs and logs in when they sit in a role's folder (`state/`, `cache/`, ...); launchd does not make them.

## Permissions

macOS asks for a permission (screen recording, files, the microphone, ...) in the name of the process launchd started, and everything that process starts, down to a terminal and the commands typed in it, is judged under that name. Started directly, a Python service makes that name a Python whose path and signature change with each release, so each Python update asks for every permission again and leaves an old row in System Settings.

So launchd starts every service through one small program, `state/platform/launcher/agent-platform`, which runs the service as its child and stays its parent. Each permission is granted once to `agent-platform`, whichever tool or Python asks. `build` compiles it with `clang` (`xcode-select --install`) and signs it, and leaves it as it is while `launcher.c` does not change: a new binary would need every permission granted again, which is also why it sits in `state/` rather than `envs/`. `check` names a service that a machine still starts without it.

A service that holds a permission of its own, such as Full Disk Access given to its binary alone, declares `launcher = false` and is started directly: under the launcher, macOS would judge it by the launcher's permissions, and giving it that permission there would hand it to every terminal as well. `check` then names that service if a machine starts it through the launcher.

```toml
[[service]]
label = "com.example.backup"
...
launcher = false
```

A terminal keeps the name it was started under, so tabs inside a tmux server that was already running change over when that server next starts.

## Priority

launchd gives a service the default share of CPU and memory. A service the operator works through, such as the screen of a client, declares `process_type = "Interactive"` (launchd's `ProcessType`): macOS then treats it like the app in front and does not put it behind other work, such as a heavy build, when CPU and memory run short. `Background`, `Standard` and `Adaptive` are the other values launchd takes; `build` refuses anything else.

```toml
[[service]]
label = "com.example.client"
...
process_type = "Interactive"
```

## Keeping every machine up to date

A change merged on GitHub reaches a machine's running copy only once that machine's checkout pulls it, builds it and restarts what runs it. `platform update` does that for every repository marked `auto_update` in `repos.toml`, and the `com.synforger.platform-update` service runs it every 10 minutes on each machine, so no machine is left on an older version because nobody carried the change there.

```toml
[[repo]]
name = "claude-pwa-client"
...
auto_update = true
restart_on = ["backend/", "pyproject.toml", "uv.lock"]
restart_ignore = ["backend/tests/"]
hold_restart = ["pgrep", "-f", "^[^ ]*python[^ ]* -m backend\\.voice_call\\.worker"]
```

For each such repository it:

1. leaves the checkout alone, and says so, when it is on another branch, has local changes to tracked files, or has diverged from its branch
2. fetches the branch and fast-forwards to it
3. syncs the tool's environment when `pyproject.toml` or `uv.lock` changed (the same sync as `build`, with the machine's `extras`)
4. runs `prepare` when anything changed
5. restarts the tool's resident services (`keep_alive`, chosen by `tool`, so a machine's own label that `replaces` the product's is the one restarted) when a path under `restart_on` changed and not only paths under `restart_ignore` (such as the service's tests, which the running service never loads), and waits until each runs and is still the same process a few seconds later

A restart waits while `hold_restart` exits 0, such as during a call. What is left (a held restart, a failed step) is kept in `state/platform/update.json` and done on the next run even when no new commit arrives. A fetch that fails is tried again on the next run, and counts as a failure only after three runs in a row, since another job fetching the same checkout can make one fetch fail on a ref lock. The command prints a line only for what it did, and exits 1 when a repository failed.

`update` does not rewrite plists: a change to `services.toml` or to where an environment lives still needs `build`, then `bootout` and `bootstrap` of that service.

## Templates

A repository made from a template (`personal-template` or `agent-template`) names it in `repos.toml`:

```toml
[[repo]]
name = "some-tool"
...
template = "personal-template"
```

The template is itself a repository in the list. `platform check` reads the files the template ships from the template's checkout, then prints one line per repository:

```
template drift: tools/some-tool from personal-template: 12 missing, 9 differ, 29 same
```

`missing` files are in the template but not in the repository, `differ` files are in both with different content, `same` files are identical. These are counts to read, not problems: they do not change the exit status, and bringing a repository back in line is that repository's own work.

Which files a template ships comes from the template's own sync list:

- `agent-template` lists them in `.synced-paths.txt` (paths relative to its `src/`; a trailing `/` stands for a whole folder; `!` lines are declared not synced and are skipped).
- `personal-template` has no list file; its `install:core` copies `_core/` except what the `--exclude=` flags in `_core/scripts/install-core.sh` name, and those flags are read as the list.

A template that is not in the list, is not checked out, or has neither list is reported as a problem.

## Tests

```sh
task ci
```
