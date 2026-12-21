"""One line per `platform update` run in state/platform/logs/update-timing.jsonl: the seconds each stage of each repository took.

Called by update.py at the end of a run, while it holds the update's lock, so no two runs write at once. The log
`update.out` says what a run did and is silent when it did nothing; this file says where the time went, also for a
run that did nothing (the fetch and the check of every repository), so it gets a line every run.

A line is `{"at": <time the run ended>, "total_s": <whole run>, "stages": [{"repo": <name or null>, "stage": <name>,
"s": <seconds>}, ...]}`; a stage that ran commands under `time -l` (verify) also has `max_rss_mb` (the largest memory
any command held), `user_s` and `sys_s` (CPU seconds). A stage that belongs to no repository (`lock`, `reload`, `rotate`) has `repo` null. The file is
cut by the same rule as the services' logs (log_rotation.py).

The first line of a run that came through `platform update` also has `front`, the seconds before the run's own clock
began: `{"process_s": <from the process starting to bin/platform's first line, null when the process's start cannot be
read>, "import_s": <the import of the command in bin/platform>, "load_s": <the platform and the manifest read>}`.
`process_s` is read from `ps` to the second, so it is up to 1 s long.
"""
import json
import os
import subprocess
from dataclasses import dataclass
from datetime import datetime

from agent_platform.core.platform import Platform
from agent_platform.update import log_rotation
from agent_platform.update._internal.timeline import StageTime

TIMING_FILE = "state/platform/logs/update-timing.jsonl"
# About 3 KB a line (8 repositories, a handful of stages each) every 10 minutes: 1 MB holds 2-3 days, and with the
# earlier pieces the file shows the last 10 days or so.
MAX_TIMING_BYTES = 1024 * 1024
KEPT_PIECES = 3
# Seconds are written to the millisecond; a stage shorter than that is 0.0.
SECONDS_DIGITS = 3
PS = "/bin/ps"
PS_TIMEOUT_S = 5
# `ps -o lstart` prints the start as `Mon Dec 21 20:05:16 2026` in the local time.
PS_START_FORMAT = "%a %b %d %H:%M:%S %Y"


@dataclass(frozen=True)
class FrontTime:
    """The seconds a `platform update` spent before its own clock began: `process_s` from the process starting to
    bin/platform's first line (None when `ps` cannot say), `import_s` in importing the command, `load_s` in reading
    the platform and the manifest."""

    process_s: float | None
    import_s: float
    load_s: float


def seconds_since_process_start(now_s: float) -> float | None:
    """The seconds from this process starting to `now_s` (a `time.time()`), to the second; None when `ps` cannot say."""
    try:
        answer = subprocess.run([PS, "-o", "lstart=", "-p", str(os.getpid())], capture_output=True, text=True,
                                timeout=PS_TIMEOUT_S, env={**os.environ, "LC_ALL": "C"}, check=True)
        started_s = datetime.strptime(answer.stdout.strip(), PS_START_FORMAT).timestamp()
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    # `ps` cuts the start down to the second, so the seconds can come out up to 1 s long, never negative.
    return max(now_s - started_s, 0.0)


def append(platform: Platform, *, at: str, total_s: float, stage_times: list[StageTime],
           front: FrontTime | None = None) -> None:
    """Add the line of one run, with `front` when the run came through `platform update`; the file is cut first when
    it has grown past `MAX_TIMING_BYTES`."""
    path = platform.root / TIMING_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    log_rotation.rotate(path, max_bytes=MAX_TIMING_BYTES, kept_pieces=KEPT_PIECES)
    stages = [_stage_entry(each) for each in stage_times]
    line = {"at": at, "total_s": round(total_s, SECONDS_DIGITS), "stages": stages}
    if front is not None:
        line["front"] = {"process_s": None if front.process_s is None else round(front.process_s, SECONDS_DIGITS),
                         "import_s": round(front.import_s, SECONDS_DIGITS), "load_s": round(front.load_s, SECONDS_DIGITS)}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(line, ensure_ascii=False) + "\n")


def _stage_entry(each: StageTime) -> dict:
    """The log entry of one stage, with the cost of its commands when it has one."""
    entry = {"repo": each.repo, "stage": each.stage, "s": round(each.seconds, SECONDS_DIGITS)}
    if each.cost is not None:
        entry |= {"max_rss_mb": each.cost.max_rss_mb, "user_s": each.cost.user_s, "sys_s": each.cost.sys_s}
    return entry
