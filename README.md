# agent-platform

One folder for everything an agent works with: its tools, its body, the settings people write, the state tools keep, the references it reads, the environments tools run in, and what can be thrown away.

This repository holds the list of what goes into that folder and the `platform` command, which builds it on a Mac, switches the machine over to it, checks it, and keeps it up to date.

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

## Requirements

- macOS. Services run under launchd, and the launcher is compiled with `clang` and signed with `codesign` (`xcode-select --install`).
- Python 3.11 or newer as `python3` on `PATH` (the Python that comes with macOS is older), also on the `PATH` of a launchd service: `/opt/homebrew/bin` or `/usr/local/bin`.
- `git` and [uv](https://docs.astral.sh/uv/).
- [Task](https://taskfile.dev/), Node.js and [pnpm](https://pnpm.io/), which `platform build` uses to build the client's screen.
- For `platform update` to take new versions of the tools marked `require_ci` in `repos.toml`: the [GitHub CLI](https://cli.github.com/) signed in. The guard also needs [bats](https://github.com/bats-core/bats-core).

Each tool the platform holds has requirements of its own; read its README.

## Setup

The list in `repos.toml` is the one its maintainer runs. Read it, `services.toml` and `layout.toml` first: they say what is cloned, which services are installed and what is linked into the home.

1. Clone this repository into the platform:

   ```sh
   git clone https://github.com/Synforger/agent-platform.git ~/agent-platform/manifest
   cd ~/agent-platform/manifest
   ```

2. `repos.toml` clones over SSH. Without an SSH key on GitHub, have the clones go over HTTPS instead:

   ```sh
   mkdir -p ~/agent-platform/config/platform
   cat > ~/agent-platform/config/platform/clone.toml <<'TOML'
   [[rewrite]]
   from = "git@github.com:Synforger/"
   to = "https://github.com/Synforger/"
   TOML
   ```

3. Build. This writes under `~/agent-platform/` only:

   ```sh
   bin/platform build
   ```

4. Configure the tools in `~/agent-platform/config/<tool>/`, as each tool's README says.

5. Look at what a switch-over would change on this machine, then run it. End every Claude Code session first; it does not start while one runs.

   ```sh
   bin/platform cutover --plan
   bin/platform cutover
   bin/platform check
   ```

The switch-over puts links and commands into `~/.local/bin/`, installs the services of `services.toml` into `~/Library/LaunchAgents/` and starts them. `bin/platform rollback` undoes it, and takes out the services installed since.

From then on the `com.synforger.platform-update` service **runs new code on this machine by itself**: every 10 minutes it brings the repositories marked `auto_update` to the head of their branch (see [Keeping every machine up to date](#keeping-every-machine-up-to-date)). When it moves the guard (`guard-dispatcher`), it runs that repository's `scripts/bootstrap-machine.sh`, which points the machine's git hooks and `gh` at the guard. To keep a repository where it is, add it to `~/agent-platform/config/platform/repos.toml`:

```toml
[[repo]]
name = "guard-dispatcher"
auto_update = false
```

## Commands

```sh
bin/platform build              # folders, clones, environments, and the entry points staged under state/platform/staged/
bin/platform check              # what is missing or wrong in a built platform
bin/platform build --no-envs    # the same without building environments
bin/platform cutover            # switch this machine over to the built platform (run it again to resume)
bin/platform rollback           # undo every switch-over step done so far, and take out the services installed since
bin/platform update             # bring each auto-updated checkout to its branch's head, with what the change needs, install and reload the services as declared, run the agents' machine-state checks when due, and cut logs past 5 MB
bin/platform reload <label>...  # reload or install services now, such as one whose program name changed
bin/platform memguard           # watch the memory and stop the newest heavy bundles while it runs short (what the com.synforger.memguard service runs, see "Memory guard")
bin/platform records share      # make two accounts' conversation records one folder (unshare takes it back, --plan only prints)
```

`build` writes only under the platform root. The home is left as it is until a switch-over installs what is staged.

## Files

- `layout.toml` — the top-level folders, the roles, and the entry points in the home that lead into the platform (links and commands)
- `repos.toml` — which repository sits where, which branch the running copy follows, and which template it was made from
- `services.toml` — the resident services, rendered into launchd plists, and the [openings Tailscale has to them](#openings-through-tailscale)
- `load-line.toml` — the machine's load above which agents' tabs hold back new heavy runs (tests, builds), as ratios of the core count counted in CPU; the client's watch and the hooks read it, and nothing is held back without it

## Switching a machine over

A machine that already runs the tools and agents from their old places switches over with `platform cutover`. What to move, copy and rewrite on that machine is listed in `config/platform/cutover.toml`; `platform cutover --plan` prints every step. Every step records how to undo it, so a switch-over that stops resumes where it stopped, and `platform rollback` puts the home back. The services that `update` or `reload` installed are not steps of the switch-over: once every step is undone, `rollback` takes each declared or recorded service whose plist in `~/Library/LaunchAgents/` is still one of this platform (its `AGENT_PLATFORM_ROOT` names this root) out of launchd and removes the plist, with a line `undone  install:<label>`; a service recorded as installed whose plist is already gone is taken out of launchd as well. A link or command that `update` put in after the switch-over ([below](#links-and-commands-in-the-home)) is recorded as the step the switch-over would have recorded, so `rollback` takes it out with the rest (line `undone  link:<path>` or `undone  command:<name>`). A plist from before the platform stays. While `update` or `reload` is running none of these is taken out: `rollback` says so and exits 1, and running it again takes them out.

When a checkout that Claude Code runs in moves (a `[[move]]`), the switch-over also brings Claude Code's view of it along, for every config folder named in `claude_config_dirs`:

```toml
claude_config_dirs = ["~/.claude"]
```

- the conversation folders under `<config folder>/projects/` are renamed to the new path
- what Claude Code kept about the old path (whether it trusts the folder, its allowed tools) is copied to the new path, so a session started there does not stop at the question whether to trust the folder

After a switch-over, `platform check` also names a moved checkout that a config folder trusted at the old path and does not trust at the new one, and a service the switch-over started, or any other declared one whose plist is installed, that is not loaded, not running, or keeps exiting and starting again, with the log to read (one declared `stopped` is not expected to run). It also names a link or command in the home that does not lead where the build staged it, such as one still pointing at a checkout's old place.

The guard's entry points in the home (`~/.git-hooks/` and `~/.local/bin/gh`) are not in `layout.toml`. The guard's own `scripts/bootstrap-machine.sh` writes them, and a machine's switch-over runs it once the guard's repository is in place, so the guard can rearrange its files without the manifest falling behind.

A service or command of a tool with an environment runs that environment's own entry point, written `{env}/bin/<entry point>` in `services.toml`, and gets no `UV_PROJECT_ENVIRONMENT`. `uv run` would need that variable to find the environment, and every process the service starts, such as a terminal, would inherit it and point its own `uv run` at the service's environment. `build` refuses a service of such a tool that starts from `{uv}`. When a tool's dependencies change, run `build` again before restarting its service: the environment is synced there, not at start.

## Settings of one machine

What differs from one machine to the next is written under `config/platform/` in the platform, outside this repository.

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

An entry labelled like a product service, without `replaces`, adds to that service on that machine instead: its fields are laid over the product's, the way a same-named entry in `repos.toml` adds to a product repository. It is the place for what only that machine has, such as the [Tailscale openings](#openings-through-tailscale) it has to a product service:

```toml
[[service]]
label = "com.claudepwa.backend"

[[service.tailscale]]
mode = "serve"
port = 443
target = "http://127.0.0.1:8766"
```

A service run every so many seconds sets `interval` (launchd's `StartInterval`; it also runs once when loaded). `build` makes the folders a service runs and logs in when they sit in a role's folder (`state/`, `cache/`, ...); launchd does not make them.

A machine whose usual load sits higher or lower than the product's line changes single keys of `load-line.toml` in `config/platform/load-line.toml`; every key it leaves out keeps the product's value. `platform check` names a key missing from the two together, a table or key the line does not have, a value of the wrong type or not above 0, an exit line (`tab_exit_ratio`) not below the entry line (`tab_ratio`), a `pressure_stop` other than 1, 2 or 4 (the pressure levels macOS reports), and a `platform_tier` that is not a tier's folder (a relative path from the agent's folder):

```toml
[line]
ratio = 2.0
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
2. fetches the branch, asks what the repository requires of the new head (below), and fast-forwards to it
3. syncs the tool's environment when `pyproject.toml` or `uv.lock` changed (the same sync as `build`, with the machine's `extras`)
4. runs `prepare` when anything changed
5. runs `activate`, when the repository declares one, after a move
6. restarts the tool's resident services (`keep_alive`, chosen by `tool`, so a machine's own label that `replaces` the product's is the one restarted) when a path under `restart_on` changed and not only paths under `restart_ignore` (such as the service's tests, which the running service never loads), and waits until each runs and is still the same process a few seconds later. A restart takes the service out of launchd (`bootout`), waits until its old process has ended (up to 3 minutes: a server with open screens ends slowly under load, and a new one started before that cannot take its port), loads it again and watches it; a restart that fails after the service was taken out loads it again

The fetches of every repository to take are made at once, and the repositories are then taken one at a time: those whose branch has a new head first, the newest commit first, then the rest in the order of `repos.toml`, then those with a new head that declare `verify` commands (they run for minutes, so the others are not kept waiting behind them), with this repository last. A restart waits while a hold command exits 0, such as during a call. A service can declare its own `hold_restart` in `services.toml` (the same form as the repository's); without one, the repository's applies. A command that cannot be started counts as busy. A service can also declare its own `restart_on`, for a program that shares a checkout with another: then only a change under those paths restarts it, and the repository's `restart_on` no longer does. Its `prepare`, a command run in the checkout, runs before that restart and in `build`, such as to compile the program; when it fails, the old process keeps running and the next run tries again. What is left (a held restart, a failed step) is kept in `state/platform/update.json` and done on the next run even when no new commit arrives. The record also keeps the commit the steps were last owed for (`applied`): when someone moved the checkout forward by hand (a `git pull` in the running copy), the next run owes the steps for the files between that commit and the checkout's head, says so in a `caught` line, and runs them, so the hand move does not leave an old environment or an unrestarted service. The steps owed are also run while a new head is held back. The command prints a line only for what it did, and exits 1 when a repository failed.

A change merged while a run is already going may have been missed by that run's fetch, and `launchctl kickstart` of a service that is running does nothing, so it would wait for the run after the next 10 minutes. Whoever kicks the update (the step that lands a merge, on this machine and on the other one) therefore first creates `state/platform/update-rerun` or sets its modification time to now. A run that ends and finds the file newer than its own start (taken before its fetches) goes through everything once more under the same lock, and its first line is `rerun   requested at <time> during the run`. The second pass is the last: the file is not looked at again, so a caller that asks again during it cannot keep the update going. A file older than the run's start asks for nothing, and `update` never removes it. Each pass adds its own line to the timing log.

### A fetch that fails

A fetch that fails is tried again on the next run, and counts as a failure only after three runs in a row, since a failure of the network mostly passes by itself. Each failed fetch is logged with its kind, read from what git and ssh said: `connection` (timed out, reset, closed, no route or no name), `authentication` (the key or token was refused), `ref-race` (another git process moved the same ref meanwhile) or `other`. Git adds "make sure you have the correct access rights" to both of the first two, so the words around it decide. The streak is counted whatever the kinds, and `platform check` names a repository whose fetch has failed three runs in a row, with each kind and how many runs it took.

### What a new head must pass

A repository can ask for more before a new head is taken. Each is declared in `repos.toml` and none is needed by a repository that does not name it:

- `require_ci = true`: every GitHub Actions run on the new head has finished green. A head that a pull request made, whose tree is the same as that pull request's head and whose runs are all green, is green at once, without waiting for the runs the merge starts on the branch; a run of the head itself that has failed still holds it back, and a different tree (the branch moved on before the merge) waits for the head's own runs. A head with no run of its own (a repository whose Actions run on pull requests only) is judged by the runs on the head of the pull request that merged it. A head whose runs are red, still running, or not known (none yet, or `gh` cannot answer) is not taken; the next run asks again, and only while the head differs from the checkout. While the head's runs are still running (merges that follow each other keep it so), the checkout moves instead to the newest commit behind the head, among the last 10 on the branch's first-parent line, whose runs are green; red ones are passed over, and when none is green the head is held as before. The run after that takes the head once it is green. For some seconds after a merge GitHub may not name the pull request that made it yet; while the head is younger than a minute and the answer rests on such a gap, the same run asks again every second instead of leaving the head to the next run, and says so in an `asked` line. An answer GitHub is sure of is not asked for again.
- `verify = [[...], ...]`: commands run one after another in a fresh checkout of the new head (a detached worktree under `cache/platform/verify/`, removed afterwards; a folder and a registration that a killed run left are cleared first). All must exit 0, each within 600 s, and a command that runs out of time is killed with everything it started. They run on the machine in use and under the update's lock, so they are the short checks of this machine; `update-timing.jsonl` shows what they cost (below). A head that fails is not checked again until a newer one arrives.
- `verify_full = [[...], ...]`: the long commands a full check of a head runs besides `verify`. `platform update` never reads this key; it is for a person, or a run at night, that starts them in a fresh checkout of the head.
- `activate = [...]`: a command run in the checkout after the move. If it fails right after the move, the checkout goes back to the commit it was at, the failed commit is not tried again until a newer one arrives, and `activate` runs once more on the old one. For a tool without an environment or services.
- `freeze = "reason"`: this machine leaves the repository where it is. Set it in the machine's `config/platform/repos.toml`, where an entry named like a product repository adds to it. A freeze without a reason is refused. `platform check` prints the reason as a line to read and does not name a frozen checkout for being off its branch, such as a fix run detached before its merge.

The guard is updated this way: its head is taken when the whole suite is green on GitHub, this machine runs the install tests and the doctor in a fresh checkout, and `bootstrap-machine.sh` then points the machine's entry points at the clone and ends with the doctor. Nothing of the agents' own settings is distributed by it.

Nothing here may hang the update, which holds one lock for every repository: a fetch has 120 s and, when it failed on the connection or on a `ref-race`, one more try at once (its ssh gives up on a connection that went quiet after about 15 s, unless the machine names its own ssh command in `GIT_SSH_COMMAND`, `GIT_SSH` or the checkout's `core.sshCommand`), `gh` 60 s, each `verify` command 600 s, `activate` 300 s and a hold command 30 s. A fetch that fails twice, or runs past its time, is a failed fetch of the connection kind, a check or an activation past its time has failed, and a hold command past its time says busy.

What was held back, and why, is in `update.json` under `held_back`. A check that failed is said with the tests it named as failed and the end of both its outputs; the whole output of the last one is in `state/platform/logs/last-failed-check.log`. `platform check` prints a head that is red or does not work on this machine as a problem, and a head still waiting for its Actions or a frozen repository as a line to read.

### Resident services' plists

At the end of each run `update` makes every service's plist again from the manifest files as they are then (a repository pulled in this run may be the manifest itself) and compares it with the one installed in `~/Library/LaunchAgents/`, as parsed contents rather than bytes. A service whose plist is the same is not touched, so running it again changes nothing.

On a machine that has switched over, a declared service without an installed plist, such as one added to the machine's `services.toml`, is installed and started: its plist is put in `~/Library/LaunchAgents/`, loaded with `bootstrap`, and a service that keeps running is watched like a restart is. One that runs every so many seconds runs once as it is loaded. `hold_restart` is not asked, since nothing is running yet. A line `install <label>` says so. If any of that fails, the service is taken out again when this run loaded it and the plist is removed, and the same plist is tried on three runs, then left until the declaration changes. Two kinds are not installed by `update`: one declared `stopped`, and one with `launcher = false`, since macOS asks for its permissions in its own name and the answer needs someone in front of the Mac. `platform check` names a service that is declared and not installed, and `platform reload <label>` installs and starts it.

For an installed plist that differs:

1. If its program, the first word of `ProgramArguments` (the launcher, or the program of a service with `launcher = false`), is not the one installed, it is left: macOS asks for permissions in that name, and the answer needs someone in front of the Mac. The same goes for the job that runs `update` itself, which would end its own run when taken out. `platform check` names each, with the days it has waited, and `platform reload <label>` does it by hand.
2. If the service's `hold_restart` (or its repository's) says busy, it is left until a later run.
3. Otherwise it is taken out with `launchctl bootout`, waited for until `launchctl print` no longer lists it (exit 113), given the new plist and loaded with `bootstrap`. A service that is not loaded gets the plist and is not started. A service that keeps running is watched like a restart is.
4. If any of that fails, the old plist is put back and loaded again: the service is taken out first when the new plist may be loaded, since one that dies under `keep_alive` stays loaded. The line says when the old plist could not be put back, or when the service does not run with it either. When it could not be put back, or the service was left out of launchd, it is loaded again on a later run even if the installed file by then matches the declaration, and `platform reload` after a recorded failure does that at once. The same plist is tried on three runs, then left until the declaration changes, since each try takes the service down.

A service a machine declares in place of the product's (`replaces`) is handled the same way, since the manifest already holds it instead. A service that runs every so many seconds runs once when it is loaded again. The plist is a copy of the declaration: a key written into the installed file by hand is replaced. The record keeps what each installed plist was when it last matched its declaration, so `platform check` names a change made by hand as a problem before a reload drops it, a held or waiting line says it will be dropped, and a reload that dropped one says so. The reload itself goes ahead as before. A service update has not yet seen in line with its declaration has nothing to compare with, and is not named.

What happened to each service (installed, reloaded, held, waiting, failed) is kept in `update.json` under `services`; `platform check` prints waiting and failed ones as problems (`service install failed` or `service reload failed`) and held ones as lines to read.

```sh
bin/platform reload com.example.tool   # reload or install now, whatever update leaves to a person; run it in front of the Mac
```

`reload` of a service that has no installed plist installs it and starts it. If launchd holds the label although no plist is installed, `reload` takes it out first; `update` records a failure instead.

### Links and commands in the home

`layout.toml` declares links (`[[link]]`) and commands (`[[command]]`) in the home. The switch-over puts in the ones declared then; one declared later has no step to put it in, and the switch-over cannot run while a session does. So on a machine that has switched over (it has started a service), every run of `update` writes the staged `links.json` and the command scripts (`bin/<name>` under `state/platform/staged`) again from the declaration as it is then, with the functions `build` uses, and looks at the place of each declared link and command:

| What is at the place | What `update` does |
|---|---|
| nothing | puts in the link, or a copy of the staged script (line `place   link <path> -> <target>` or `place   command <path>`), and records the step in `state/platform/cutover.json` |
| the same link (same target), or a script with the same bytes | nothing |
| anything else: a link to another place, a file written by hand or by an older declaration, a folder | leaves it as it is, says so once (line `skip    <path>: <why> (left as it is)`), and says it again only when the reason changes |

`platform check` names every place that does not hold what is staged (`entry point not installed`), so a place `update` left stays a problem until it is cleared: remove it, and the next run puts the declared one in. What `update` left is kept in `update.json` under `entry_points`. A failure to put one in (`failed  link <path>: ...`) counts as a failure of the run and is tried again on the next. A link or command taken out of the declaration is not taken out of the home. A machine that has not switched over is left as it is, and so are its staged files: `build` writes them there.

### Logs

Each run of `update` ends by cutting the services' logs: every `StandardOutPath` and `StandardErrorPath` of an installed plist of a declared service that has reached 5 MB is copied to `<log>.1` (with the log's permissions) and emptied in place, and the earlier pieces move up to `<log>.3`; the one past it is dropped. launchd opens these files for appending, so the service goes on writing from the start of the same file and nothing restarts; lines written between the copy and the emptying are lost. A line `rotate  <log>` says which were cut.

Every run that took the lock also adds one line to `state/platform/logs/update-timing.jsonl`, `{"at": ..., "total_s": ..., "stages": [{"repo": ..., "stage": ..., "s": ...}, ...]}` (the `verify` stage also has `max_rss_mb`, the largest memory any command held, and `user_s` and `sys_s`, the CPU seconds, read from `/usr/bin/time -l`), with the seconds of each stage of each repository (`inspect`, `fetch`, `gate`, `verify`, `move`, each step, `hold`, `restart`) and of the run itself (`lock`, `reload`, `resident-checks:<agent>` when an agent's checks were started, `rotate`; `repo` is null), also for a run that did nothing and so left no line in `update.out`. The file is cut like the services' logs, at 1 MB with three earlier pieces beside it. A repository that was skipped (not cloned, frozen, on another branch) has no `fetch`, and one whose head did not move has no `gate`.

### Machine-state checks of the agents

An agent that ships `agents/<name>/.tooling/startup/resident-checks.sh` has it started by `update`, after the repositories and the services. `update` does not wait for it: it starts a process of its own (`python -m agent_platform.update.resident_run`, in a session of its own and with its standard streams cut from the update's), adds one `started` line to `update.out` and goes on, so the script's minutes never hold the update's lock or the repositories behind it. That process runs the script with the interpreter its `#!` line names, as exec would (its execute permission does not matter, since a writer that replaces the file can drop it) with the agent's folder as its working directory and at most 300 seconds, stopping the script's process group when the time ends, and puts what the script prints on stdout in `state/startup/<name>/resident.txt` through a temporary file and a rename, so the agent's startup reads the machine's state from one file instead of measuring it itself.

The checks are due when this run took a new commit into a repository, or when the agent's `resident.txt` is missing or older than 60 minutes; any other run does not start them, since measuring every 10 minutes would be 144 times a day. While the checks of an agent are still running, which `state/startup/<name>/resident.pid` says (the process writes its pid there as it starts and removes it as it ends; a pid no process holds is a file left by a run that was killed, and is written again), a later update does not start a second run for it. A script that exits non-zero, cannot be started or is still running after 300 seconds leaves a `resident.txt` whose first line is `resident_checks: failed (<reason>)` and nothing of what the file held before. Agents without the script are left alone.

## Permissions

macOS asks for a permission (screen recording, files, the microphone, ...) in the name of the process launchd started, and everything that process starts, down to a terminal and the commands typed in it, is judged under that name. Started directly, a Python service makes that name a Python whose path and signature change with each release, so each Python update asks for every permission again and leaves an old row in System Settings.

So launchd starts every service through one small program, `state/platform/launcher/agent-platform`, which runs the service as its child and stays its parent. Each permission is granted once to `agent-platform`, whichever tool or Python asks. `build` compiles it with `clang` (`xcode-select --install`) and signs it, and leaves it as it is while `launcher.c` does not change: a new binary would need every permission granted again, which is also why it sits in `state/` rather than `envs/`. `check` names a service that a machine still starts without it.

A service that holds a permission of its own, such as Full Disk Access given to its binary alone, declares `launcher = false` and is started directly: under the launcher, macOS would judge it by the launcher's permissions, and giving it that permission there would hand it to every terminal as well. `check` then names that service if a machine starts it through the launcher. `update` does not install such a service: `platform reload <label>`, run in front of the Mac, does.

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

## Memory guard

`com.synforger.memguard` (`bin/platform memguard`) keeps a machine from running out of memory under heavy runs. Every 3 seconds it reads the memory pressure level (`kern.memorystatus_vm_pressure_level`) and the memory the system can hand out (free, speculative, purgeable and file-backed pages) from the kernel, without starting a process. At level 4, or under 1 GB available, it stops (`SIGSTOP`) the newest heavy bundle, one bundle at a time with 15 seconds between two; at level 1 with 2 GB or more available, and 30 seconds after the last stop, it lets the oldest stopped bundle go on (`SIGCONT`). Nothing is killed, and a guard that ends lets every bundle go on.

`heavy-run --label <name> [--where auto|local|<machine>] -- <command...>` is the command that lets a heavy run (a test run, a build, a browser run) in when the machine has the room, and waits when not. `layout.toml` links it into `~/.local/bin/` from the `personal-template` runner, so it can be typed from any folder (a machine that has switched over gets the link from `update`, [as any entry point declared later](#links-and-commands-in-the-home)); the claim it takes is the one described next.

A heavy bundle is the command of a claim in `state/platform/heavy-claims/<pid>.json` (`pid`, `label`, `sid` or `pwa_sid` for the tab, `started`) and the processes under it, found by parentage, since a browser a test starts is outside the runner's process group. Never stopped, with everything under them: `claude`, `tmux`, `caffeinate`, `pnpm`, and the process that holds the update's lock (`state/platform/update.lock`).

Each stop and resume is a line in `state/platform/memguard/stopped.jsonl` with the time, the pid, `label`, `pwa_sid`, the reason and the memory read, so that a test the wall clock cut off can be read as stopped and run again. `held.json` beside it lists what is stopped now: a guard that starts reads it and lets go of what the last one left.

## Stopped on purpose

A service declared with `stopped = "reason"` stays declared while this machine keeps it out of launchd. `platform check` prints the reason as a line to read instead of `service not loaded`, and names it as a problem if it is loaded, such as after a login (launchd loads what is in `~/Library/LaunchAgents/` then). `update`, `reload` and `cutover` do not load or restart it, and `update` and `reload` do not install it. Writing the field does not take a running service out: do that with `launchctl bootout`. To end the stop, remove the line and load the service with `launchctl bootstrap`; one that has no installed plist is installed as any newly declared service is.

## Openings through Tailscale

A port that Tailscale opens to the tailnet (`tailscale serve`) or to the internet (`tailscale funnel`) stays open until someone closes it, also after what answered it is gone. So each opening is declared in `services.toml` (the product's or the machine's): on the service that answers it, one `[[service.tailscale]]` table per path:

```toml
[[service]]
label = "com.example.client"
...

[[service.tailscale]]
mode = "serve"
port = 443
target = "http://127.0.0.1:8000"

[[service.tailscale]]
mode = "funnel"
port = 8443
path = "/hook"
target = "http://127.0.0.1:8001/hook"
```

| field | value |
|---|---|
| `mode` | `"serve"` (the tailnet only) or `"funnel"` (the internet too) |
| `port` | the port the outside connects to |
| `path` | the path under that port; `"/"` when left out |
| `target` | where the requests go, written as `tailscale serve status --json` shows it: the `Proxy` address of a web path, `tcp://<address>` (or `tls-terminated-tcp://<address>`) for a forwarded TCP port |

`platform check` reads `tailscale serve status --json` (from `tailscale` on `PATH`, else the command inside `/Applications/Tailscale.app`), including a `serve` or `funnel` still running in a terminal, and compares all four fields. It names as a problem an opening that is open and declared nowhere, and a declared one that is not open. The closed openings of a service declared `stopped` are not counted; the line for its stop gives the reason. When it cannot tell what is open (an opening is declared and there is no command, the command fails, or its answer holds something the check does not read), it says so as a problem. A machine with no Tailscale and no declared opening gets no line.

An opening answered by something that is not a service in these files, such as a server someone set up by hand, is declared at the top level of the same file, with the reason it is open. A table without a reason is refused:

```toml
[[tailscale]]
mode = "serve"
port = 443
path = "/screen"
target = "http://localhost:8002/screen"
reason = "screen sharing, run by its own launchd job"
```

`platform check` prints each of these reasons as a line to read and compares the opening like any other: it is a problem when it is closed or differs in a field.

Update before declaring: a `platform` from before these tables fails every command on a `[[service.tailscale]]` table, `update` included, so it cannot update itself past one (a top-level `[[tailscale]]` it silently ignores). Write the tables once the machine's `manifest/` checkout has this version.

Nothing here opens or closes an opening: that is done with `tailscale` itself.

## One record folder for two accounts

A machine with two Claude Code accounts (two entries in `claude_config_dirs`) can keep one folder of conversation records, so a conversation opens under the same id on either account. The first entry's `projects` holds the records and the second's becomes a link to it. Credentials and settings stay apart. The change moves every conversation, so run it from a terminal application outside every session, and not from a terminal of the client, which it stops:

```sh
bin/platform records share --plan    # what would move and what stops it; it changes nothing, and runs while sessions do
bin/platform records share
bin/platform records unshare         # takes the link away and gives the second account its records back
```

Both directions refuse, before they stop anything, while a Claude Code runs (an ancestor of the command counts) or an update runs, in a terminal of the client, and when the client's plist is not installed. `share` also refuses a name that both accounts have with other content, folders on different disks, and two entries that lead to one folder. They stop the client's resident service while the folders change and start it again. For that while they ignore Ctrl-C, a closed terminal and a plain kill; after a `kill -9`, running the command again also starts the client.

Every run of either direction that changes something first clones each folder that is there to `~/.claude-backup-<time>/projects/` and, for the second account, `~/.claude-backup-<time>-<its folder>/projects/`. Nothing removes these copies: the command prints them, and a person removes them once the result is seen. A run that stopped is finished by running it again, or undone by the other direction. `platform check` names a change left half done and a link that no longer leads to the records.

`unshare` gives back the entries that came from the second account, with what was written into them since. Records begun after the sharing outside those entries stay with the first account, because a record does not say which account wrote it.

## The contract with tools

A tool given `AGENT_PLATFORM_ROOT` builds its own paths as `<root>/<role>/<tool>/` for `config`, `secrets`, `state`, `references` and `cache`. Without it the tool keeps its own defaults, so a tool works the same outside a platform.

A tool that knows how this machine must be set up to use it, beyond what the platform builds, declares a command for `platform check` to ask:

```toml
[[repo]]
name = "example-tool"
check = ["python3", "scripts/check-setup.py", "--root", "{root}"]
```

`check` runs it in the repository's checkout with `AGENT_PLATFORM_ROOT` set, `{root}` and `{home}` filled in, and 30 s to finish. Exit 0 means all is well. Any other exit makes every line it printed a problem (`tool check: <path>: <line>`), or one problem with the end of its error output when it printed none. A command that cannot start or does not finish is a problem too. The command only reads: it is run at every agent's startup, and what it names is fixed by the person or the tool that owns it. An example is a tool another tool's configuration calls: the called tool knows the right command lines, so it is the one that checks that the configuration has them.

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
- `personal-template` lists them in `_core/.tooling/template/paths.base.txt` (paths relative to `_core/`). A plain line is shipped; a `!` line is not copied and a `?` line is added only when missing, so neither is compared. A file a repository keeps as its own, with a `!` line in its `.tooling/repo/template-paths.txt`, is not counted.

A template that is not in the list, is not checked out, or has neither list is reported as a problem.

## Development

```sh
task ci
```

`task ci` runs every check, the tests included; GitHub Actions runs the same command on a pull request. See [CONTRIBUTING.md](CONTRIBUTING.md) and [how this repository is verified](docs/internals/verification.md). Report a security problem as [SECURITY.md](SECURITY.md) says.

## License

Apache-2.0 (see [LICENSE](LICENSE)). The dependencies are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
