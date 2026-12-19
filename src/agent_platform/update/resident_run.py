"""One agent's machine-state checks, run on their own in a process the update started and does not wait for.

Started by resident_checks.py as `python -m agent_platform.update.resident_run`, with its input, output and standard
streams cut from the update's. It writes its pid in `--pid-file` as it starts and removes it as it ends, so that the
update does not start a second run beside it. It runs the agent's script with the interpreter its `#!` line names, as
exec would (so the script needs no execute permission, which a writer that replaces the file can drop), in a process
group of its own, stops that group when
`--timeout` seconds end it, and puts what the script printed in the output file through a file beside it and a rename,
so a reader never sees half a file. A script that exits non-zero, cannot be started or runs out of time leaves a file
whose first line is `resident_checks: failed (<reason>)` and nothing of what the file held before.
"""
import argparse
import os
import signal
import subprocess
import sys
from pathlib import Path

from agent_platform.update._internal import running_pid

FAILED_PREFIX = "resident_checks: failed"
# How much of a failed script's stderr follows the failure line.
STDERR_TAIL = 500
# The process ended without putting its file in place.
EXIT_NOT_WRITTEN = 1
# The interpreter for a script whose first line names none, as exec falls back to the shell.
DEFAULT_INTERPRETER = ("/bin/sh",)
INTERPRETER_MARK = "#!"


def main(argv: list[str] | None = None) -> int:
    """Run the script named in `argv`, write its output file and remove the pid file; return the exit code."""
    arguments = _parse(argv)
    running_pid.save(arguments.pid_file, os.getpid())
    try:
        try:
            text = _run_script(arguments.script, arguments.agent, arguments.root, arguments.timeout)
        except Exception as error:  # noqa: BLE001  (a file that says why is better than none, whatever it was)
            text = failed_text(f"cannot run: {error}", "")
        written = write_output(arguments.output, text)
    finally:
        running_pid.remove(arguments.pid_file, os.getpid())
    if written:
        print(f"resident.txt not written: {written}", file=sys.stderr)
        return EXIT_NOT_WRITTEN
    return 0


def _parse(argv: list[str] | None) -> argparse.Namespace:
    """The paths and the limit the process was started with."""
    parser = argparse.ArgumentParser(description="Run one agent's resident checks and keep what they print.")
    parser.add_argument("--agent", type=Path, required=True, help="the agent's folder, the script's working directory")
    parser.add_argument("--script", type=Path, required=True, help="the script to run (with the interpreter of its #! line)")
    parser.add_argument("--output", type=Path, required=True, help="the file its stdout is put in")
    parser.add_argument("--pid-file", type=Path, required=True, help="the file holding this process's pid")
    parser.add_argument("--root", type=Path, required=True, help="the platform's root, given to the script")
    parser.add_argument("--timeout", type=float, required=True, help="seconds after which the script is stopped")
    return parser.parse_args(argv)


def interpreter(script: Path) -> tuple[str, ...]:
    """The command that runs `script`: its `#!` line split into words, or `DEFAULT_INTERPRETER` when it has none."""
    try:
        with script.open(encoding="utf-8", errors="replace") as handle:
            first = handle.readline()
    except OSError:
        return DEFAULT_INTERPRETER
    if not first.startswith(INTERPRETER_MARK):
        return DEFAULT_INTERPRETER
    words = tuple(first[len(INTERPRETER_MARK):].split())
    return words or DEFAULT_INTERPRETER


def _run_script(script: Path, agent: Path, root: Path, timeout_s: float) -> str:
    """Run the script and return the text for its file: its stdout, or the failure line when it did not succeed.

    The script runs in a group of its own, so that what it started goes with it when the limit ends it.
    """
    try:
        process = subprocess.Popen([*interpreter(script), str(script)], cwd=agent, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, start_new_session=True,
                                   env={**os.environ, "AGENT_PLATFORM_ROOT": str(root)})
    except OSError as error:
        return failed_text(f"cannot start: {error}", "")
    try:
        stdout, stderr = process.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        return failed_text(f"still running after {timeout_s:g} s, stopped", "")
    if process.returncode != 0:
        return failed_text(f"exit {process.returncode}", stderr)
    return stdout


def failed_text(reason: str, stderr: str) -> str:
    """The text of a file for a script that failed: the failure line, then the end of its stderr."""
    tail = stderr.strip()[-STDERR_TAIL:]
    return f"{FAILED_PREFIX} ({reason})\n" + (f"{tail}\n" if tail else "")


def write_output(path: Path, text: str) -> str | None:
    """Put `text` in `path` through a file beside it and a rename; None, or why it could not be written."""
    temporary = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    except OSError as error:
        return str(error)
    return None


if __name__ == "__main__":
    sys.exit(main())
