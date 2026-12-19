"""Start a heavy command on the other machine through `tabs remote-run`, for heavy_run.py.

  tabs remote-run <machine> --repo <name> --ref <commit> --label <label> [--cwd <folder>] [--timeout-minutes N] \
      -- <command...>

The other machine runs the command in its own checkout of the repository at the commit, behind its own gate, in the
folder `--cwd` names (written from the repository's root, and left out at the root), so what runs is the committed work
(not the work tree), and nothing is sent on the standard input. It is used only when `tabs` lists `remote-run`, when the
repository's origin is a row of the platform's repository list, when HEAD is on a branch of `origin` (it has been
pushed) and when the label is one `remote-run` takes; otherwise `plan` says in one line why the command runs here. A
`tabs remote-run` that has no `--cwd` refuses a run with one (77), which then runs here. The machine names are the
client's own, in `<platform root>/config/claude-pwa-client/config.json` (`machine_name` for this machine,
`agent_message_peers` for the others); the repositories are the rows of
`<platform root>/manifest/repos.toml` and `<platform root>/config/platform/repos.toml`, found by their `url`.

The command's exit code is `tabs remote-run`'s. A run that was not taken ends with one line `remote-run: <code>: <why>`
on the standard error and that code: 75 not started, 77 refused, 70 lost on the way; the command's own 75 or 70 has no
such line, so only a code that the line names is a refusal (`refused`).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import heavy_admission

CLIENT_CONFIG = Path("config/claude-pwa-client/config.json")
REPO_LISTS = (Path("manifest/repos.toml"), Path("config/platform/repos.toml"))
TABS_PROGRAM = "tabs"
REMOTE_COMMAND = "remote-run"
#: The exit codes of `tabs remote-run` that say the command did not run to its end there.
NOT_STARTED_EXIT = 75
REFUSED_EXIT = 77
LOST_EXIT = 70
REFUSAL_LINE = re.compile(r"^remote-run: (\d+): ")
LABEL_RULE = re.compile(r"[a-z0-9][a-z0-9:_-]{0,39}")
LOOK_TIMEOUT_SECONDS = 10.0


class RemotePlan(NamedTuple):
    """Where and what a run goes to: the machine, the repository's name in the list, the commit to run at and the folder
    to run in, written from the repository's root (empty at the root)."""

    machine: str
    repo: str
    ref: str
    cwd: str = ""


class Started(NamedTuple):
    """A `tabs remote-run` that is running: its process, the thread that passes its standard error on, and the codes
    that standard error named."""

    process: subprocess.Popen[str]
    relay: threading.Thread
    named_codes: list[int]


def read_machines(platform_root: Path) -> tuple[str | None, list[str]]:
    """This machine's name and the names of the others, from the client's configuration; none when it is not there."""
    try:
        document = json.loads((platform_root / CLIENT_CONFIG).read_text(encoding="utf-8"))
        peers = document.get("agent_message_peers", {})
        name = document.get("machine_name")
        return (name if isinstance(name, str) else None), sorted(peers) if isinstance(peers, dict) else []
    except (OSError, ValueError, AttributeError):
        return None, []


def plan(where: str, platform_root: Path, folder: Path, label: str, say: Callable[[str], None]) -> RemotePlan | None:
    """The plan for a run asked to go to `where`, or None to run here (with the reason said when something asked for
    another machine and cannot have it)."""
    this_machine, peers = read_machines(platform_root)
    machine = heavy_admission.remote_machine(where, this_machine, peers)
    if machine is None:
        if where not in (heavy_admission.WHERE_LOCAL, heavy_admission.WHERE_AUTO):
            say(f"{where} is this machine")
        return None
    if not LABEL_RULE.fullmatch(label):
        say(f"the label {label} is not one {REMOTE_COMMAND} takes")
        return None
    if not _tabs_has_remote_run():
        say(f"`{TABS_PROGRAM} {REMOTE_COMMAND}` is not there")
        return None
    origin = _git(folder, "remote", "get-url", "origin")
    head = _git(folder, "rev-parse", "HEAD")
    if not origin or not head:
        say("this is no repository with an origin")
        return None
    name = repo_name(origin, platform_root)
    if name is None:
        say(f"origin {origin} is on no row of the repository list")
        return None
    if not _git(folder, "branch", "--remotes", "--contains", head):
        say(f"HEAD {head[:9]} is not on origin (not pushed)")
        return None
    return RemotePlan(machine, name, head, _git(folder, "rev-parse", "--show-prefix").rstrip("/"))


def repo_name(origin: str, platform_root: Path) -> str | None:
    """The name of the row of the repository list whose `url` is this origin; None when no row is. The host written in
    the URL (an ssh alias, https) does not count, only the owner and the repository."""
    try:
        import tomllib  # Python 3.11 and later; without it no repository is found, and the run stays here
    except ImportError:
        return None
    wanted = _owner_and_repository(origin)
    for list_file in REPO_LISTS:
        try:
            rows = tomllib.loads((platform_root / list_file).read_text(encoding="utf-8")).get("repo", [])
        except (OSError, ValueError):
            continue
        for row in rows:
            if isinstance(row, dict) and _owner_and_repository(str(row.get("url", ""))) == wanted:
                return str(row.get("name", "")) or None
    return None


def start(remote: RemotePlan, label: str, command: list[str], timeout_minutes: float | None) -> Started:
    """Start `tabs remote-run` for the command; its standard error goes on to ours line by line."""
    folder = ["--cwd", remote.cwd] if remote.cwd else []
    timeout = [] if timeout_minutes is None else ["--timeout-minutes", f"{timeout_minutes:g}"]
    process = subprocess.Popen(
        [TABS_PROGRAM, REMOTE_COMMAND, remote.machine, "--repo", remote.repo, "--ref", remote.ref, "--label", label,
         *folder, *timeout, "--", *command], stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    named_codes: list[int] = []
    relay = threading.Thread(target=_relay_lines, args=(process, named_codes), daemon=True)
    relay.start()
    return Started(process, relay, named_codes)


def refused(started: Started, exit_code: int) -> bool:
    """Whether the run ended without the command running to its end there: its standard error named this code as
    `tabs remote-run`'s own (75, 77 or 70), and not the command's."""
    started.relay.join(LOOK_TIMEOUT_SECONDS)
    return exit_code in (NOT_STARTED_EXIT, REFUSED_EXIT, LOST_EXIT) and exit_code in started.named_codes


def _relay_lines(process: subprocess.Popen[str], named_codes: list[int]) -> None:
    """Pass each line of the process's standard error on, noting the codes a `remote-run:` line names."""
    assert process.stderr is not None
    for line in process.stderr:
        sys.stderr.write(line)
        sys.stderr.flush()
        found = REFUSAL_LINE.match(line)
        if found:
            named_codes.append(int(found[1]))


def _owner_and_repository(url: str) -> str:
    """`owner/repository` of a Git URL, without its host or `.git` (`git@h:owner/repo.git`, `https://h/owner/repo`)."""
    path = url.strip().rstrip("/").removesuffix(".git").replace(":", "/")
    return "/".join(path.split("/")[-2:]).lower()


def _tabs_has_remote_run() -> bool:
    """Whether this machine's `tabs` lists `remote-run` in its help."""
    if shutil.which(TABS_PROGRAM) is None:
        return False
    try:
        helped = subprocess.run([TABS_PROGRAM, "--help"], capture_output=True, text=True, check=False,
                                timeout=LOOK_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return REMOTE_COMMAND in helped.stdout


def _git(folder: Path, *arguments: str) -> str:
    """What git prints in the folder; empty when it fails."""
    try:
        done = subprocess.run(["git", "-C", str(folder), *arguments], capture_output=True, text=True, check=False,
                              timeout=LOOK_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""
