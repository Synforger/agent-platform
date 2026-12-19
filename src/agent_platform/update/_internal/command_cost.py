"""What a command cost: the largest memory it held and the CPU seconds it used, read from the report `/usr/bin/time -l` prints.

Called by gate.py, which runs a head's verify commands under `time -l`, by timeline.py, which keeps the cost with the
stage, and by timing_log.py, which writes it. Parsing and adding up are calculations; nothing here starts a process.
"""
import os
import re
import sys
from dataclasses import dataclass

TIME_PROGRAM = "/usr/bin/time"
BYTES_PER_MB = 1024 ** 2
# The first line of the report: `        1.23 real         0.50 user         0.20 sys`.
REAL_LINE = re.compile(r"^\s*[\d.]+\s+real\s+(?P<user>[\d.]+)\s+user\s+(?P<sys>[\d.]+)\s+sys\s*$", re.M)
RSS_LINE = re.compile(r"^\s*(?P<bytes>\d+)\s+maximum resident set size\s*$", re.M)
# Seconds and megabytes are written to a hundredth.
DIGITS = 2


@dataclass(frozen=True)
class CommandCost:
    """The largest memory (resident set, MB) and the seconds of CPU in user and system mode one or more commands used."""

    max_rss_mb: float
    user_s: float
    sys_s: float


def timed(command: tuple[str, ...]) -> tuple[str, ...]:
    """The command run under `/usr/bin/time -l`, or as it is where that program is not there."""
    if sys.platform == "darwin" and os.access(TIME_PROGRAM, os.X_OK):
        return (TIME_PROGRAM, "-l", *command)
    return command


def split_report(stderr: str) -> tuple[CommandCost | None, str]:
    """The cost the report at the end of `stderr` gives (None when there is none) and `stderr` without the report."""
    found = REAL_LINE.search(stderr)
    if found is None:
        return None, stderr
    report = stderr[found.start():]
    memory = RSS_LINE.search(report)
    if memory is None:
        return None, stderr
    cost = CommandCost(max_rss_mb=round(int(memory["bytes"]) / BYTES_PER_MB, DIGITS), user_s=float(found["user"]),
                       sys_s=float(found["sys"]))
    return cost, stderr[:found.start()]


def total(costs: list[CommandCost]) -> CommandCost | None:
    """The cost of the commands one after another: the largest memory of any, the seconds added up; None for no command."""
    if not costs:
        return None
    return CommandCost(max_rss_mb=max(each.max_rss_mb for each in costs),
                       user_s=round(sum(each.user_s for each in costs), DIGITS),
                       sys_s=round(sum(each.sys_s for each in costs), DIGITS))
