"""Hold a running runner's claim on the machine's cores, so runners that start together do not add up past them.

Called by run_bats.py. A claim is `<pid>.json` in the claims folder (`{"pid", "parallel", "started", "cwd"}`), kept
while the runner runs and removed when it ends. Under one lock a new runner counts the live claims, removes the
claims of processes that are gone, chooses its own count and writes its claim, so two runners starting in the same
moment see each other. Other tools on the machine read the same folder.
"""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from types import TracebackType

LOCK_NAME = ".lock"
CLAIM_SUFFIX = ".json"


class HeavyClaim:
    """One runner's claim of a count of cores, written when it opens and removed when it closes.

    `choose` takes the sum of the other live claims and returns this runner's count.
    """

    def __init__(self, folder: Path, choose: Callable[[int], int]) -> None:
        self.folder = folder
        self.choose = choose
        self.parallel = 0
        self.path = folder / f"{os.getpid()}{CLAIM_SUFFIX}"

    def __enter__(self) -> HeavyClaim:
        return self.open()

    def __exit__(self, exception_type: type[BaseException] | None, exception: BaseException | None,
                 traceback: TracebackType | None) -> None:
        self.close()

    def open(self) -> HeavyClaim:
        """Choose this runner's count from the other live claims and write the claim, both under the lock."""
        self.folder.mkdir(parents=True, exist_ok=True)
        with open(self.folder / LOCK_NAME, "a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.parallel = self.choose(self._claimed_by_others())
            _write_atomically(self.path, json.dumps({
                "pid": os.getpid(), "parallel": self.parallel,
                "started": datetime.now().astimezone().isoformat(timespec="seconds"), "cwd": os.getcwd()}))
        return self

    def close(self) -> None:
        """Remove the claim; a claim already gone is no error."""
        self.path.unlink(missing_ok=True)

    def _claimed_by_others(self) -> int:
        """The sum of the counts of the other live claims, removing the claims of processes that are gone."""
        total = 0
        for path in self.folder.glob(f"*{CLAIM_SUFFIX}"):
            if not path.stem.isdigit() or path == self.path:
                continue
            if not _is_alive(int(path.stem)):
                path.unlink(missing_ok=True)
                continue
            total += _read_parallel(path)
        return total


def _is_alive(pid: int) -> bool:
    """Whether a process of this id is running (one of another user counts too)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _read_parallel(path: Path) -> int:
    """The count a claim holds: 0 for one its runner removed just now, 1 for one that cannot be read, since its
    runner runs at least one file."""
    try:
        parallel = json.loads(path.read_text(encoding="utf-8")).get("parallel")
    except FileNotFoundError:
        return 0
    except (OSError, ValueError, AttributeError):
        return 1
    return parallel if isinstance(parallel, int) and parallel >= 1 else 1


def _write_atomically(path: Path, text: str) -> None:
    """Write the file whole or not at all, through a name the readers of `*.json` do not read."""
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)
