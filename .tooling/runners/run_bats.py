"""Run bats suites with a time limit per test, and name the slowest 10 tests.

Called by a Taskfile task and by CI, with the limit and then what bats takes:

  python3 .tooling/runners/run_bats.py --limit <seconds> [bats options] <files or folders>

The limit is the repository's value. The slowest are printed in pytest's `--durations` form, so a reader of
pytest output reads these too.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

SLOWEST_COUNT = 10
# A TAP result line with --timing: `ok 3 name in 186ms` or `not ok 3 name in 2004ms # ...`.
RESULT_LINE = re.compile(r"^(?:not )?ok \d+ (?P<name>.+?) in (?P<milliseconds>\d+)ms\b")


def print_slowest(durations: list[tuple[float, str]]) -> None:
    """Print the slowest tests, slowest first."""
    slowest = sorted(durations, reverse=True)[:SLOWEST_COUNT]
    print(f"===== slowest {SLOWEST_COUNT} durations =====")
    for seconds, name in slowest:
        print(f"{seconds:.2f}s call {name}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False,
                                     usage="%(prog)s --limit SECONDS [bats options] paths...")
    parser.add_argument("--limit", type=int, required=True, help="seconds one test may take")
    arguments, bats_arguments = parser.parse_known_args(argv)
    if not bats_arguments:
        parser.error("name the bats files or folders to run")

    environment = {**os.environ, "BATS_TEST_TIMEOUT": str(arguments.limit)}
    command = ["bats", "--timing", "--formatter", "tap", *bats_arguments]
    durations: list[tuple[float, str]] = []
    with subprocess.Popen(command, env=environment, stdout=subprocess.PIPE, text=True) as process:
        assert process.stdout is not None
        for line in process.stdout:
            print(line, end="", flush=True)
            result = RESULT_LINE.match(line)
            if result:
                durations.append((int(result["milliseconds"]) / 1000, result["name"]))
    print_slowest(durations)
    return process.returncode


if __name__ == "__main__":
    sys.exit(main())
