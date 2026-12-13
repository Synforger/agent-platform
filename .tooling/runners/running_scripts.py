"""Run shell test scripts under a time limit, several at a time, keeping each one's output whole.

Used by run_scripts.py, which decides which scripts run and in what order. A script runs under bash in a session of
its own, so stopping it at the limit (or when the run is interrupted) stops what it started too. Its output is kept
and given back when it ends, so scripts that ran beside each other do not interleave.
"""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import NamedTuple

# A stopped script gets this long to clean up after SIGTERM before it is killed.
STOP_GRACE_SECONDS = 5


class ScriptResult(NamedTuple):
    """One script's run: its exit code (None when it was stopped at the limit), what it printed and its seconds."""

    path: Path
    exit_code: int | None
    output: str
    seconds: float

    def is_timed_out(self) -> bool:
        """Whether the script was stopped at the limit."""
        return self.exit_code is None

    def is_red(self) -> bool:
        """Whether the script failed or ran out of time."""
        return self.exit_code != 0


class RunningScripts:
    """The scripts that run now. Safe to call from several threads: each thread runs one script at a time."""

    def __init__(self, limit_seconds: float) -> None:
        self.limit_seconds = limit_seconds
        self._lock = threading.Lock()
        self._running: set[subprocess.Popen[str]] = set()
        self._is_open = True

    def run(self, script: Path) -> ScriptResult | None:
        """Run one script and give its result, or None when no script may start any more.

        No script may start after one is red (failed or out of time) or after `stop_all`.
        """
        started = time.monotonic()
        with self._lock:
            if not self._is_open:
                return None
            # A session of its own lets the limit stop the script's children too.
            process = subprocess.Popen(["bash", str(script)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, text=True, errors="replace", start_new_session=True)
            self._running.add(process)
        try:
            output, _ = process.communicate(timeout=self.limit_seconds)
            exit_code: int | None = process.returncode
        except subprocess.TimeoutExpired:
            _stop_group(process)
            output, _ = process.communicate()
            exit_code = None
        finally:
            with self._lock:
                self._running.discard(process)
        result = ScriptResult(script, exit_code, output, time.monotonic() - started)
        if result.is_red():
            self._close_to_new_scripts()
        return result

    def stop_all(self) -> None:
        """Start no other script and stop every one that runs now, with what it started."""
        with self._lock:
            self._is_open = False
            running = list(self._running)
        for process in running:
            _stop_group(process)

    def _close_to_new_scripts(self) -> None:
        """Let the scripts that run now end, and start no other."""
        with self._lock:
            self._is_open = False


def _stop_group(process: subprocess.Popen[str]) -> None:
    """Stop the script and everything it started: SIGTERM first, SIGKILL when it does not end."""
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=STOP_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
    except ProcessLookupError:
        process.wait()
