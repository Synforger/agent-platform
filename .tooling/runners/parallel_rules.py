"""Choose how many test files a runner runs at a time, from the machine's load line and the other runners' claims.

Called by run_bats.py through heavy_claim.py, with values already read: this file touches no file, state or command.
"""

from __future__ import annotations

#: The states of the machine's load line (load_line.py) in which a runner runs one file at a time.
NARROWING_STATES = frozenset({"narrow", "stop"})


def choose_parallel(default: int, cores: int, line_state: str | None, claimed_by_others: int) -> int:
    """The files to run at a time: 1 on a narrowed line, else what the cores leave after the other runners' claims.

    `line_state` is None when the machine writes no load line. The result is never below 1 and never above
    `default`, so a runner never waits for a share: when the others hold every core it still runs one file.
    """
    if line_state in NARROWING_STATES:
        return 1
    return max(1, min(default, cores - claimed_by_others))
