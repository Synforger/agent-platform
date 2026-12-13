"""Split the test files of a run into N shards of about the same weight, so N CI jobs each run one.

Used by run_bats.py and ci_seconds.py. It touches no file: they read the weights and the logs and hand them here. A
file weighs its seconds in `.tooling/repo/test-seconds.txt` (one `<path> <seconds>` line each), or the count of its
tests when that file does not name it. The heaviest file goes first into the lightest shard (longest processing time
first), with ties broken by the path and by the shard's number, so the same files and weights always split the same
way. The seconds come from a run on a machine (`run_bats.py --write-seconds`) or from the logs of a CI run, where
run_bats.py heads each file's output with its seconds (`ci_seconds.py`).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import NamedTuple

SHARD_PATTERN = re.compile(r"^(?P<index>\d+)/(?P<count>\d+)$")
SECONDS_LINE = re.compile(r"^(?P<path>\S(?:.*\S)?)\s+(?P<seconds>\d+(?:\.\d+)?)$")
SECONDS_DECIMALS = 1
AGAIN_NOTE = " again by itself"
FILE_HEADER = re.compile(
    rf"^===== (?P<path>\S(?:.*\S)?) \((?P<seconds>\d+(?:\.\d+)?)s\)(?:{re.escape(AGAIN_NOTE)})? =====$")
RED_LINE = re.compile(r"^(?:bats|scripts): red: (?P<path>\S(?:.*\S)?)$")
# A line of `gh run view --log`: the job's name, the step's name and the time, each before a tab or a space.
RUN_LOG_LINE = re.compile(r"^(?P<job>[^\t]+)\t[^\t]*\t\d{4}-\d{2}-\d{2}T[0-9:.]+Z ?(?P<text>.*)$")


class ShardError(ValueError):
    """A shard or a weights file this cannot read; its message is the one line to print."""


class JobSeconds(NamedTuple):
    """What one CI job's log says of its files: the seconds of each file it ran, and the files it named red."""

    seconds: dict[str, float]
    red: frozenset[str]

    def green_seconds(self) -> dict[str, float]:
        """The seconds of the files the job did not name red."""
        return {path: value for path, value in self.seconds.items() if path not in self.red}


class Shard(NamedTuple):
    """The shard a job runs: the index-th of count, counted from 1."""

    index: int
    count: int

    def label(self) -> str:
        """The shard as it is written: `k/N`."""
        return f"{self.index}/{self.count}"


def parse_shard(text: str) -> Shard:
    """The shard written as `k/N`, with N one or more and k from 1 to N."""
    match = SHARD_PATTERN.match(text.strip())
    if not match:
        raise ShardError(f"the shard is not `k/N` with whole numbers: {text!r}")
    shard = Shard(int(match["index"]), int(match["count"]))
    if shard.count < 1 or not 1 <= shard.index <= shard.count:
        raise ShardError(f"the shard {shard.label()} needs N of 1 or more and k from 1 to N")
    return shard


def parse_seconds(text: str, source: str) -> dict[str, float]:
    """The seconds of each file named in a weights file; blank lines and `#` lines are skipped."""
    seconds: dict[str, float] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = SECONDS_LINE.match(stripped)
        if not match:
            raise ShardError(f"{source}:{number}: not `<path> <seconds>`: {line!r}")
        seconds[match["path"]] = float(match["seconds"])
    return seconds


def format_seconds(seconds: dict[str, float]) -> str:
    """The text of a weights file: one `<path> <seconds>` line each, sorted by path."""
    return "".join(f"{path} {value:.{SECONDS_DECIMALS}f}\n" for path, value in sorted(seconds.items()))


def merge_seconds(previous: dict[str, float], current: dict[str, float],
                  is_present: Callable[[str], bool]) -> dict[str, float]:
    """The seconds of this run over the previous lines, keeping a previous line only for a file still there."""
    merged = {path: value for path, value in previous.items() if is_present(path)}
    merged.update(current)
    return merged


def file_header(path: str, seconds: float, *, is_again: bool = False) -> str:
    """The line run_bats.py prints above a file's output, which a CI log keeps and ci_seconds.py reads."""
    return f"===== {path} ({seconds:.{SECONDS_DECIMALS}f}s){AGAIN_NOTE if is_again else ''} ====="


def read_run_log(text: str) -> dict[str, JobSeconds]:
    """Each job's files and seconds from the text of `gh run view --log`, by the job's name.

    Only a line of the log's shape whose text is a file's header or a red file's line counts. A file run again by
    itself takes the seconds of the later run.
    """
    seconds: dict[str, dict[str, float]] = {}
    red: dict[str, set[str]] = {}
    for line in text.splitlines():
        log_line = RUN_LOG_LINE.match(line.rstrip("\r"))
        if not log_line:
            continue
        job, body = log_line["job"], log_line["text"]
        if header := FILE_HEADER.match(body):
            seconds.setdefault(job, {})[header["path"]] = float(header["seconds"])
        elif red_line := RED_LINE.match(body):
            red.setdefault(job, set()).add(red_line["path"])
    return {job: JobSeconds(seconds.get(job, {}), frozenset(red.get(job, ())))
            for job in sorted(seconds.keys() | red.keys())}


def green_seconds(jobs: dict[str, JobSeconds]) -> dict[str, float]:
    """The seconds of every file a job ran and did not name red; a file in two jobs takes the larger."""
    seconds: dict[str, float] = {}
    for job in jobs.values():
        for path, value in job.green_seconds().items():
            seconds[path] = max(value, seconds.get(path, value))
    return seconds


def split(weights: dict[str, float], count: int) -> list[list[str]]:
    """The files in count shards, each shard's files in the order they were given out (heaviest first)."""
    shards: list[list[str]] = [[] for _ in range(count)]
    loads = [0.0] * count
    for path in sorted(weights, key=lambda name: (-weights[name], name)):
        lightest = min(range(count), key=lambda number: (loads[number], number))
        shards[lightest].append(path)
        loads[lightest] += weights[path]
    return shards
