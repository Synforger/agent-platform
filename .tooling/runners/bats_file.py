"""Run one bats file in its own process and read its TAP result: the part of the bats runner that touches a process.

Used by run_bats.py, which decides which files run beside each other and which run again.
"""

from __future__ import annotations

import re
import subprocess
import time
from typing import NamedTuple

# A TAP result line with --timing: `ok 3 name in 186ms`, or `not ok 3 name in 2004ms # timeout after 2s`.
RESULT_LINE = re.compile(r"^(?P<not>not )?ok \d+ (?P<name>.+?) in (?P<milliseconds>\d+)ms\b(?P<rest>.*)$")
TIMEOUT_MARK = "# timeout after"


class CaseResult(NamedTuple):
    """One test of a file."""

    name: str
    seconds: float
    passed: bool
    timed_out: bool


class FileResult(NamedTuple):
    """One file's run: the exit code of its bats, what it printed, its tests and its seconds."""

    path: str
    exit_code: int
    output: str
    tests: tuple[CaseResult, ...]
    seconds: float

    def failed_tests(self) -> tuple[CaseResult, ...]:
        """The tests that did not pass."""
        return tuple(test for test in self.tests if not test.passed)

    def only_timed_out(self) -> bool:
        """Whether the file is red, and every test that failed failed by running past the limit."""
        failed = self.failed_tests()
        return self.exit_code != 0 and bool(failed) and all(test.timed_out for test in failed)


def read_tests(output: str) -> tuple[CaseResult, ...]:
    """The tests of a TAP stream with their seconds."""
    tests = []
    for line in output.splitlines():
        result = RESULT_LINE.match(line)
        if result:
            tests.append(CaseResult(result["name"], int(result["milliseconds"]) / 1000, not result["not"],
                                    TIMEOUT_MARK in result["rest"]))
    return tuple(tests)


def run_file(path: str, environment: dict[str, str], bats_options: list[str]) -> FileResult:
    """Run one bats file with its own process; its output is kept whole, to be printed when the file is done."""
    started = time.monotonic()
    completed = subprocess.run(["bats", "--timing", "--formatter", "tap", *bats_options, path], env=environment,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False)
    return FileResult(path, completed.returncode, completed.stdout, read_tests(completed.stdout),
                      time.monotonic() - started)
