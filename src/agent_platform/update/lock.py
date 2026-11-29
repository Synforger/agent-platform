"""The update's lock: whatever updates the platform, restarts its services or writes the update's record holds it.

Taken by update.py (`platform update` and `platform reload`), by records/sharing.py and by cutover.py (the end of
`platform rollback`).
"""
import fcntl
from contextlib import contextmanager
from typing import Iterator

from agent_platform.core.platform import Platform

LOCK_FILE = "state/platform/update.lock"


class UpdateRunningError(RuntimeError):
    """Someone else holds the update's lock."""


@contextmanager
def hold(platform: Platform) -> Iterator[None]:
    """Hold the update's lock for the body; raise UpdateRunningError at once when someone else holds it."""
    path = platform.root / LOCK_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise UpdateRunningError("another update is running") from error
        yield
