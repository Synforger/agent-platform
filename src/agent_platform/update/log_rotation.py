"""Cut a resident service's log when it has grown past a size, keeping a few earlier pieces beside it.

`update` calls `rotate_logs` on every run. launchd opens a job's StandardOutPath and StandardErrorPath for appending,
so the log is copied aside and then emptied in place, as logrotate's `copytruncate` does: the service goes on writing
to the same file from its start and nothing restarts. Lines written between the copy and the emptying are lost.
"""

from __future__ import annotations

import os
import plistlib
import shutil
from pathlib import Path

from agent_platform.core.manifest import Manifest
from agent_platform.core.platform import Platform

# A log past this size is cut. The largest log a service wrote over about a month of use was 7 MB.
MAX_LOG_BYTES = 5 * 1024 * 1024
# Earlier pieces kept beside a log: `<log>.1` (the newest) to `<log>.3`, so one log takes at most 20 MB.
KEPT_PIECES = 3
LOG_KEYS = ("StandardOutPath", "StandardErrorPath")


def rotate_logs(manifest: Manifest, platform: Platform) -> tuple[list[str], int]:
    """Cut the logs of every declared service whose plist is installed; return a line per log cut or failed, and the failures."""
    lines: list[str] = []
    failures = 0
    for service in manifest.services:
        for log in installed_logs(platform.in_home(f"Library/LaunchAgents/{service.label}.plist")):
            try:
                if rotate(log, max_bytes=MAX_LOG_BYTES, kept_pieces=KEPT_PIECES):
                    lines.append(f"rotate  {log}")
            except OSError as error:
                lines.append(f"failed  {log}: not rotated: {error}")
                failures += 1
    return lines, failures


def installed_logs(plist_path: Path) -> list[Path]:
    """The log files an installed plist sends the job's output to; empty when there is no plist or it cannot be read."""
    try:
        job = plistlib.loads(plist_path.read_bytes())
    except (OSError, plistlib.InvalidFileException, ValueError):
        return []
    paths = [Path(job[key]) for key in LOG_KEYS if isinstance(job.get(key), str)]
    return list(dict.fromkeys(paths))


def rotate(log: Path, *, max_bytes: int, kept_pieces: int) -> bool:
    """Cut `log` when it is `max_bytes` or more: shift the earlier pieces up, copy it to `<log>.1`, empty it.

    Returns whether it was cut. The piece past `kept_pieces` is dropped, and the new piece has the log's permissions.
    """
    if not log.is_file() or log.stat().st_size < max_bytes:
        return False
    for number in range(kept_pieces - 1, 0, -1):
        older = piece(log, number)
        if older.exists():
            older.replace(piece(log, number + 1))
    first = piece(log, 1)
    # Made private before anything is written to it: a log closed to other users may not lie open while it is copied.
    first.touch(mode=0o600)
    shutil.copyfile(log, first)
    shutil.copymode(log, first)
    os.truncate(log, 0)
    return True


def piece(log: Path, number: int) -> Path:
    """The earlier piece `number` of `log` (1 is the newest)."""
    return log.with_name(f"{log.name}.{number}")
