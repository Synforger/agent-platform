"""Decide whether a heavy run may start now, from values already read: this file touches no file, state or command.

Called by heavy_run.py. A run is let in when the memory has room (free and inactive memory of at least 3 GB and
memory-pressure level 1), when the machine's load line (load_line.py) does not narrow it or no other heavy run is
live, and when no other heavy run was let in a moment ago, so the one that came first has taken its memory before the
next reads it. A line that is `narrow` or `stop` is the one parallel_rules.py narrows to one file at a time, and
here it lets one heavy run in at a time. It also names the other machine a run may go to (`remote_machine`).
"""

from __future__ import annotations

from datetime import datetime

import memory_reading
import parallel_rules

#: Free and inactive memory a run needs to start, in GB.
MIN_FREE_GB = 3.0
#: The memory-pressure level of a machine that is not short of memory.
CALM_LEVEL = 1
#: Seconds after one heavy run was let in before the next may be: a started command takes its memory in that time.
SETTLE_SECONDS = 10.0
WAIT_MEMORY = "memory"
WAIT_LINE = "line"
WAIT_SETTLE = "settle"
CI_FALSE_WORDS = frozenset({"", "0", "false", "no"})
WHERE_LOCAL = "local"
WHERE_AUTO = "auto"
#: Seconds a run waits for this machine before it tries the other one, when `--where` is `auto`.
REMOTE_AFTER_SECONDS = 60.0


def skip_reason(platform_root: str, ci: str, is_macos: bool, has_reading_override: bool) -> str | None:
    """Why a command runs as it is, with no waiting; None when it goes through the gate.

    There is no gate without a platform folder (the machine is not set up for it), in CI (the runner is a machine of
    its own) and where memory cannot be read (not macOS, unless a test names a reading).
    """
    if not platform_root:
        return "no platform folder"
    if ci.strip().lower() not in CI_FALSE_WORDS:
        return "CI"
    if not is_macos and not has_reading_override:
        return "not macOS"
    return None


def heavy_runs(documents: list[dict[str, object]]) -> list[dict[str, object]]:
    """The claims that heavy_run.py wrote, among all the live claims: those with a label."""
    return [document for document in documents if document.get("label")]


def seconds_since_last_entry(documents: list[dict[str, object]], now: datetime) -> float | None:
    """Seconds since the latest heavy run was let in, or None when none is live or none has a readable time."""
    entered: list[datetime] = []
    for document in heavy_runs(documents):
        try:
            entered.append(datetime.fromisoformat(str(document["started"])))
        except (KeyError, ValueError):
            continue
    return (now - max(entered)).total_seconds() if entered else None


def waiting_reason(reading: memory_reading.MemoryReading, line_state: str | None, live_heavy_count: int,
                   seconds_since_entry: float | None, *, settle_seconds: float = SETTLE_SECONDS) -> str | None:
    """Why a run waits (`memory`, `line` or `settle`), or None when it may start.

    `line_state` is None when the machine writes no load line; `live_heavy_count` and `seconds_since_entry` are those
    of the other heavy runs.
    """
    if reading.free_gb < MIN_FREE_GB or reading.level != CALM_LEVEL:
        return WAIT_MEMORY
    if line_state in parallel_rules.NARROWING_STATES and live_heavy_count > 0:
        return WAIT_LINE
    if seconds_since_entry is not None and seconds_since_entry < settle_seconds:
        return WAIT_SETTLE
    return None


def remote_machine(where: str, this_machine: str | None, peers: list[str]) -> str | None:
    """The machine a run goes to: the one `where` names, or with `auto` the only other machine; None to run here.

    `where` is `local`, `auto` or a machine's name; a name that is this machine's own is no other machine.
    """
    if where == WHERE_LOCAL:
        return None
    if where == WHERE_AUTO:
        others = [peer for peer in peers if peer != this_machine]
        return others[0] if len(others) == 1 else None
    return None if where == this_machine else where
