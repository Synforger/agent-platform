"""Which processes of a program run on this machine, the caller's own ancestors included.

Used by the cutover and by the sharing of conversation records, which both refuse to start while a Claude Code
runs. macOS's `pgrep` leaves out the ancestors of the process that asks, so run from inside a session it does
not see that very session; the process table lists them all.
"""
import subprocess


def pids_named(name: str) -> list[int]:
    """The ids of the processes whose program is called `name`, lowest first; a process table that cannot be read raises."""
    done = subprocess.run(["ps", "-axo", "pid=,comm="], capture_output=True, text=True, check=True)
    return named_in(done.stdout, name)


def named_in(table: str, name: str) -> list[int]:
    """The ids in a `pid comm` table whose program's file name is `name` (a comm can be a path with spaces)."""
    found = []
    for line in table.splitlines():
        pid, _, program = line.strip().partition(" ")
        if pid.isdigit() and program.strip().rsplit("/", 1)[-1] == name:
            found.append(int(pid))
    return sorted(found)
