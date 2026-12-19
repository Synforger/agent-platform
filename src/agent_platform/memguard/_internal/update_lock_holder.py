"""The process that holds the update's lock.

Called by memory_guard.py before it stops a bundle: the update must not be stopped while it holds the lock, since every
repository's update and the services' restarts wait behind it.
"""
import subprocess
from pathlib import Path

from agent_platform.update.lock import LOCK_FILE

LSOF_TIMEOUT_S = 10


def holder_pids(root: Path) -> frozenset[int]:
    """The ids of the processes that have the lock file open; empty when none has or `lsof` cannot be run."""
    try:
        done = subprocess.run(["lsof", "-t", str(root / LOCK_FILE)], capture_output=True, text=True, timeout=LSOF_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return frozenset()
    return frozenset(int(word) for word in done.stdout.split() if word.isdigit())
