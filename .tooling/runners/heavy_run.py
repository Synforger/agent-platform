#!/usr/bin/env python3
"""Run a heavy command (a test run, a build, a browser run) when the machine has the memory for it, and wait when not.

  python3 .tooling/runners/heavy_run.py --label <name> [--where auto|local|<machine>] [--poll-seconds N] \
      [--report-seconds N] [--settle-seconds N] -- <command...>
  heavy-run --label <name> ... -- <command...>

The platform links `~/.local/bin/heavy-run` to this file (the manifest's layout), so a folder that does not carry these
runners, such as an agent's, runs the same intake. That is why this one runner has a `#!` line and execute permission.

Under `$AGENT_PLATFORM_ROOT` on a Mac it lets the command in when the free and inactive memory is at least 3 GB and the
memory-pressure level is 1, one run at a time (heavy_admission.py has the rules, including the machine's load line and
the pause after each entry). Until then it waits, and every 30 seconds (`--report-seconds`) it says on stderr

  heavy_run: waiting <label> free=<GB> level=<level>

(with ` reason=line` or ` reason=settle` added when it is not the memory that holds it). The memory is read without
starting a process (memory_reading.py). The order is the lock of `state/platform/heavy-claims/` that run_bats.py and
run_scripts.py take their claims under (heavy_claim.py); this run's claim there is `<pid>.json` and adds `label`,
`sid` (the `PWA_SID` of the tab that called, empty without one) and `command_pid`, for the watcher of the machine's
memory that stops the bundle that started last.

`--where` says which machine runs it. `local` is this one, as above. A machine's name runs the committed HEAD there
through the client's `tabs remote-run` (remote_run.py) and returns its exit code. It runs here, with one line saying
why, when `tabs` has no `remote-run`, the repository is on no row of the platform's repository list, HEAD is not on
origin (not pushed), the label is not one `remote-run` takes, the name is this machine's own, or `tabs remote-run` says
on its standard error that it did not take the run (exit 75 not started, 77 refused, 70 lost on the way). `auto` (the
default) waits for this machine's room, and when it has not come in 60 seconds (`--remote-after-seconds`) and there is
one other machine, tries it at each report; after a 75 it tries again at the next report, after a 77 or 70 it does not,
and the run goes on waiting here. `--remote-timeout-minutes` is passed on to `tabs remote-run`. A run on the other
machine is not sent the standard input.

The command's exit code is this command's exit code (128 + n when a signal n ended it; 127 when it is not found, 126
when it cannot be run); an interrupt or a terminate to this run goes on to the command. Without `$AGENT_PLATFORM_ROOT`,
off macOS, in CI (`CI` set and not 0 or false), where the memory cannot be read, and for a command started by another
heavy_run (the outer one already holds the place), the command runs as it is, with no wait.
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from types import FrameType
from typing import NamedTuple

sys.dont_write_bytecode = True

import heavy_admission  # noqa: E402
import heavy_claim  # noqa: E402
import held_parallel  # noqa: E402
import load_line  # noqa: E402
import memory_reading  # noqa: E402
import remote_run  # noqa: E402

ACTIVE_VARIABLE = "HEAVY_RUN_ACTIVE"
SESSION_VARIABLE = "PWA_SID"
CI_VARIABLE = "CI"
DEFAULT_POLL_SECONDS = 2.0
DEFAULT_REPORT_SECONDS = 30.0
EXIT_USAGE = 2
EXIT_CANNOT_RUN = 126
EXIT_NOT_FOUND = 127
EXIT_SIGNAL_BASE = 128
EXIT_INTERRUPTED = 130
FORWARDED_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def parse_arguments(argv: list[str]) -> argparse.Namespace:
    """The options before the first `--` and the command after it; a missing command or label is a usage error."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False,
                                     usage="heavy_run.py --label <name> [options] -- <command...>")
    parser.add_argument("--label", required=True, help="what the run is (test:backend, build, e2e), named in the claim")
    parser.add_argument("--where", default=heavy_admission.WHERE_AUTO,
                        help="`local`, `auto` (here, then the other machine) or a machine's name [%(default)s]")
    parser.add_argument("--remote-after-seconds", type=float, default=heavy_admission.REMOTE_AFTER_SECONDS,
                        help="seconds `auto` waits for this machine before it tries the other [%(default)s]")
    parser.add_argument("--remote-timeout-minutes", type=float, default=None,
                        help="the time limit `tabs remote-run` is asked for [its own]")
    parser.add_argument("--poll-seconds", type=float, default=DEFAULT_POLL_SECONDS,
                        help="seconds between two looks at the memory while waiting [%(default)s]")
    parser.add_argument("--report-seconds", type=float, default=DEFAULT_REPORT_SECONDS,
                        help="seconds between two `waiting` lines [%(default)s]")
    parser.add_argument("--settle-seconds", type=float, default=heavy_admission.SETTLE_SECONDS,
                        help="seconds after another heavy run was let in before this one may be [%(default)s]")
    separator = argv.index("--") if "--" in argv else len(argv)
    arguments = parser.parse_args(argv[:separator])
    arguments.command = argv[separator + 1:]
    if not arguments.command or not arguments.label.strip():
        parser.error("a non-empty --label and a command after `--` are required")
    return arguments


def main(argv: list[str] | None = None) -> int:
    arguments = parse_arguments(sys.argv[1:] if argv is None else argv)
    skip = heavy_admission.skip_reason(
        os.environ.get(held_parallel.PLATFORM_VARIABLE, ""), os.environ.get(CI_VARIABLE, ""),
        sys.platform == "darwin", bool(os.environ.get(memory_reading.OVERRIDE_VARIABLE)))
    if skip is not None or os.environ.get(ACTIVE_VARIABLE):
        return run_as_it_is(arguments.command)
    try:
        return run_through_gate(arguments, Path(os.environ[held_parallel.PLATFORM_VARIABLE]))
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED


def run_as_it_is(command: list[str]) -> int:
    """Replace this process with the command, so its exit code and signals are its own."""
    try:
        os.execvp(command[0], command)
    except FileNotFoundError:
        print(f"heavy_run: command not found: {command[0]}", file=sys.stderr)
        return EXIT_NOT_FOUND
    except OSError as error:
        print(f"heavy_run: cannot run {command[0]}: {error.strerror}", file=sys.stderr)
        return EXIT_CANNOT_RUN


class Entry(NamedTuple):
    """How a wait ended: a command started here, or the exit code of a run that ended on the other machine. Neither
    means the memory cannot be read and the command runs as it is."""

    process: subprocess.Popen[bytes] | None = None
    exit_code: int | None = None


def say(line: str) -> None:
    """One line of this gate on stderr."""
    print(f"heavy_run: {line}", file=sys.stderr, flush=True)


def run_through_gate(arguments: argparse.Namespace, platform_root: Path) -> int:
    """Wait for room (here, or for `auto` on the other machine too), run the command with this run's claim held, and
    return its exit code."""
    claim = heavy_claim.HeavyClaim(platform_root / held_parallel.CLAIMS_FOLDER, lambda claimed_by_others: 1)
    try:
        if arguments.where not in (heavy_admission.WHERE_LOCAL, heavy_admission.WHERE_AUTO):
            remote = plan_remote(arguments, platform_root, say_why_here=True)
            end = run_planned(remote, arguments) if remote is not None else RemoteEnd(None)
            if end.exit_code is not None:
                return end.exit_code
        entry = wait_and_start(arguments, claim, platform_root)
        if entry.exit_code is not None:
            return entry.exit_code
        if entry.process is None:
            return run_as_it_is(arguments.command)
        return wait_for(entry.process)
    except FileNotFoundError:
        say(f"command not found: {arguments.command[0]}")
        return EXIT_NOT_FOUND
    except OSError as error:
        say(f"cannot run {arguments.command[0]}: {error.strerror}")
        return EXIT_CANNOT_RUN
    finally:
        claim.close()


class RemoteEnd(NamedTuple):
    """How a run on the other machine ended: the command's exit code, or None when the run was not taken, with the
    code `tabs remote-run` said it by."""

    exit_code: int | None
    not_taken_by: int | None = None


def plan_remote(arguments: argparse.Namespace, platform_root: Path, *,
                say_why_here: bool) -> remote_run.RemotePlan | None:
    """Where the command goes, or None to run here (the reason said when `say_why_here`)."""
    return remote_run.plan(arguments.where, platform_root, Path.cwd(), arguments.label,
                           lambda reason: say(f"{arguments.label} runs here: {reason}") if say_why_here else None)


def run_planned(remote: remote_run.RemotePlan, arguments: argparse.Namespace) -> RemoteEnd:
    """Run the command on the other machine and wait for its end."""
    started = remote_run.start(remote, arguments.label, arguments.command, arguments.remote_timeout_minutes)
    code = wait_for(started.process)
    if remote_run.refused(started, code):
        say(f"{arguments.label} was not taken by {remote.machine} ({code}), so it runs here")
        return RemoteEnd(None, code)
    return RemoteEnd(code)


def wait_and_start(arguments: argparse.Namespace, claim: heavy_claim.HeavyClaim, platform_root: Path) -> Entry:
    """Look at the memory until the claim is let in and the command has started. With `--where auto`, once the wait
    passes `--remote-after-seconds`, the other machine is tried at each report."""
    waited_since = time.monotonic()
    next_report = waited_since
    has_waited = False
    remote_possible = arguments.where == heavy_admission.WHERE_AUTO
    remote: remote_run.RemotePlan | None = None
    while True:
        reading = memory_reading.read_memory()
        if reading is None:
            say(f"the memory cannot be read, so {arguments.label} runs without waiting")
            return Entry()
        reason, process = try_to_start(arguments, claim, reading, load_line.read_line_state(platform_root))
        if process is not None:
            if has_waited:
                say(f"entered {arguments.label} after {time.monotonic() - waited_since:.0f} s "
                    f"free={reading.free_gb:.1f} level={reading.level}")
            return Entry(process)
        if time.monotonic() >= next_report:
            say(waiting_line(arguments.label, reading, reason))
            next_report = time.monotonic() + arguments.report_seconds
            if remote_possible and time.monotonic() - waited_since >= arguments.remote_after_seconds:
                remote = remote or plan_remote(arguments, platform_root, say_why_here=False)
                end = run_planned(remote, arguments) if remote is not None else RemoteEnd(None)
                if end.exit_code is not None:
                    return Entry(exit_code=end.exit_code)
                remote_possible = end.not_taken_by == remote_run.NOT_STARTED_EXIT
        has_waited = True
        time.sleep(arguments.poll_seconds)


def try_to_start(arguments: argparse.Namespace, claim: heavy_claim.HeavyClaim,
                 reading: memory_reading.MemoryReading,
                 line_state: str | None) -> tuple[str | None, subprocess.Popen[bytes] | None]:
    """Under the claims' lock, start the command if the reading and the other heavy runs let it in.

    Returns why it waits (None when it was let in) and the started process (None when it waits).
    """
    reason: str | None = None
    started: list[subprocess.Popen[bytes]] = []

    def admit(documents: list[dict[str, object]]) -> bool:
        nonlocal reason
        reason = heavy_admission.waiting_reason(
            reading, line_state, len(heavy_admission.heavy_runs(documents)),
            heavy_admission.seconds_since_last_entry(documents, datetime.now().astimezone()),
            settle_seconds=arguments.settle_seconds)
        return reason is None

    def start() -> dict[str, object]:
        process = subprocess.Popen(arguments.command, env={**os.environ, ACTIVE_VARIABLE: arguments.label})
        started.append(process)
        return {"label": arguments.label, "sid": os.environ.get(SESSION_VARIABLE, ""), "command_pid": process.pid}

    claim.try_open(admit, start)
    return reason, started[0] if started else None


def waiting_line(label: str, reading: memory_reading.MemoryReading, reason: str | None) -> str:
    """The line said every report interval while a run waits."""
    line = f"waiting {label} free={reading.free_gb:.1f} level={reading.level}"
    return line if reason == heavy_admission.WAIT_MEMORY else f"{line} reason={reason}"


def wait_for(process: subprocess.Popen[bytes] | subprocess.Popen[str]) -> int:
    """Let an interrupt, a terminate or a hangup go on to the command while waiting for it, and return its exit code."""
    def forward(signal_number: int, frame: FrameType | None) -> None:
        process.send_signal(signal_number)

    before = {signal_number: signal.signal(signal_number, forward) for signal_number in FORWARDED_SIGNALS}
    try:
        code = process.wait()
    finally:
        for signal_number, handler in before.items():
            signal.signal(signal_number, handler)
    return EXIT_SIGNAL_BASE - code if code < 0 else code


if __name__ == "__main__":
    sys.exit(main())
