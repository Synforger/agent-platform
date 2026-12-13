"""Write the seconds each test file took in a GitHub Actions run, from the logs of its jobs, in test-seconds.txt's form.

Run by hand, after a run of the gates that ran every test (a push to the base branch):

  python3 .tooling/runners/ci_seconds.py --run <run id> [--repo <owner/name>] [--write .tooling/repo/test-seconds.txt]

run_bats.py and run_scripts.py head each file's output with `===== <path> (<seconds>s) =====`, and a CI log keeps those
lines. This reads the log of every job with `gh run view <id> --log` and takes the seconds of each file no job named red
(`bats: red: <path>` or `scripts: red: <path>`), so a run with a red job still gives the seconds of its green files. A file run again by itself
takes the seconds of the later run, and a file in two jobs the larger. Without --write it prints the text of the
seconds file; --write writes it to that file, keeping a line the run did not replace when its file is still there
under --root. Each job's count of files and sum of seconds goes to the standard error.
Exit codes: 0 done, 1 gh failed or the log names no file's seconds, 2 a command line or seconds file this cannot use,
69 `gh` is not installed.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

sys.dont_write_bytecode = True

import shards  # noqa: E402

GH_COMMAND = ("gh",)
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_ENVIRONMENT = 69


class LogError(RuntimeError):
    """`gh` could not print the run's log; the message is what it said."""


def read_log(run_id: str, repository: str | None, *, gh_command: Sequence[str] = GH_COMMAND) -> str:
    """The text of `gh run view <id> --log`, the logs of every job of the run."""
    command = [*gh_command, "run", "view", run_id, "--log"] + (["--repo", repository] if repository else [])
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise LogError(completed.stderr.strip() or f"{' '.join(command)} exited {completed.returncode}")
    return completed.stdout


def print_jobs(jobs: dict[str, shards.JobSeconds]) -> None:
    """Each job's count of green files and the sum of their seconds, and the red files left out."""
    for name, job in jobs.items():
        green = job.green_seconds()
        print(f"ci_seconds: {name}: {len(green)} files, {sum(green.values()):.1f}s"
              f"{f', {len(job.red)} red left out' if job.red else ''}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("--run", required=True, help="the id of the GitHub Actions run")
    parser.add_argument("--repo", help="the repository of the run as owner/name [the one gh finds here]")
    parser.add_argument("--write", type=Path, help="the seconds file to write [print the text instead]")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="the repository's root [the current folder]")
    arguments = parser.parse_args(argv)
    if not arguments.run.isdigit():
        parser.error(f"--run is the number of a run: {arguments.run!r}")
    if shutil.which(GH_COMMAND[0]) is None:
        print("ci_seconds: gh is not installed (brew install gh)", file=sys.stderr)
        return EXIT_ENVIRONMENT
    try:
        previous = (shards.parse_seconds(arguments.write.read_text(encoding="utf-8"), str(arguments.write))
                    if arguments.write and arguments.write.is_file() else {})
    except shards.ShardError as error:
        print(f"ci_seconds: {error}", file=sys.stderr)
        return EXIT_USAGE
    try:
        jobs = shards.read_run_log(read_log(arguments.run, arguments.repo))
    except LogError as error:
        print(f"ci_seconds: gh could not print the log of run {arguments.run}: {error}", file=sys.stderr)
        return EXIT_FAILED

    seconds = shards.green_seconds(jobs)
    print_jobs(jobs)
    if not seconds:
        print(f"ci_seconds: the log of run {arguments.run} names no green file's seconds", file=sys.stderr)
        return EXIT_FAILED
    print(f"ci_seconds: run {arguments.run}: {len(seconds)} files from {len(jobs)} jobs", file=sys.stderr)
    if not arguments.write:
        print(shards.format_seconds(seconds), end="")
        return 0
    merged = shards.merge_seconds(previous, seconds, lambda path: (arguments.root / path).is_file())
    arguments.write.write_text(shards.format_seconds(merged), encoding="utf-8")
    print(f"ci_seconds: wrote {len(merged)} lines to {arguments.write} "
          f"({len(seconds)} from the run, {len(merged) - len(seconds)} kept)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
