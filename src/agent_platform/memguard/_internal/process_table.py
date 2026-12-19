"""The processes of the machine as `ps` lists them, and who descends from whom.

Called by memory_guard.py when it has to pick the processes of a bundle, and when it checks that a process it stopped is
still the same one. `list_processes` starts one `ps`; the rest are calculations on its answer.
"""
import os
import subprocess
from collections import defaultdict
from dataclasses import dataclass

PS_TIMEOUT_S = 10
# `lstart` is five words: weekday, month, day, time, year.
LSTART_WORDS = 5
# The programs whose processes are never stopped, with everything under them: a conversation, the terminal that holds
# it, the program that keeps the Mac awake, and pnpm, which holds a lock on the package store while it writes.
PROTECTED_PROGRAMS = ("claude", "tmux", "caffeinate")
PROTECTED_PROGRAM_PREFIX = "pnpm"
# How many leading words of a command line name its program: `node /path/to/pnpm.cjs` names it in the second.
PROGRAM_WORDS = 2


@dataclass(frozen=True)
class ProcessInfo:
    """One process: its id, its parent's, the start time `ps` prints (which tells two uses of one id apart) and its command line."""

    pid: int
    parent_pid: int
    started: str
    command: str


def list_processes() -> list[ProcessInfo]:
    """Every process `ps` lists; empty when `ps` cannot be run."""
    try:
        done = subprocess.run(["ps", "-axo", "pid=,ppid=,lstart=,command="], capture_output=True, text=True,
                              timeout=PS_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [info for info in (_parse(line) for line in done.stdout.splitlines()) if info is not None]


def is_protected(command: str) -> bool:
    """Whether the command line is one of the programs that are never stopped."""
    for word in command.split()[:PROGRAM_WORDS]:
        name = os.path.basename(word)
        if name in PROTECTED_PROGRAMS or name.startswith(PROTECTED_PROGRAM_PREFIX):
            return True
    return False


def subtree(processes: list[ProcessInfo], root_pid: int, *, protected_pids: frozenset[int]) -> list[ProcessInfo]:
    """The process `root_pid` and all that descend from it, parents first, leaving out a protected process (one that
    `is_protected` names or whose id is in `protected_pids`) together with everything under it."""
    children: dict[int, list[ProcessInfo]] = defaultdict(list)
    by_pid = {}
    for info in processes:
        children[info.parent_pid].append(info)
        by_pid[info.pid] = info
    if root_pid not in by_pid:
        return []
    found: list[ProcessInfo] = []
    pending = [by_pid[root_pid]]
    seen = {root_pid}
    while pending:
        info = pending.pop(0)
        if info.pid in protected_pids or is_protected(info.command):
            continue
        found.append(info)
        for child in children[info.pid]:
            if child.pid not in seen:
                seen.add(child.pid)
                pending.append(child)
    return found


def _parse(line: str) -> ProcessInfo | None:
    """One line of `ps`, or None for a line that is not a process."""
    words = line.split(None, 2 + LSTART_WORDS)
    if len(words) < 2 + LSTART_WORDS or not words[0].isdigit() or not words[1].isdigit():
        return None
    command = words[2 + LSTART_WORDS] if len(words) > 2 + LSTART_WORDS else ""
    return ProcessInfo(pid=int(words[0]), parent_pid=int(words[1]), started=" ".join(words[2:2 + LSTART_WORDS]),
                       command=command)
