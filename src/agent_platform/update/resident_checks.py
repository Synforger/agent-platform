"""Run each agent's machine-state checks after an update and keep what they print where the agent's startup reads it.

Called by update.py while it holds the update's lock, so one run at a time measures the machine. An agent that ships an
executable `.tooling/startup/resident-checks.sh` gets it run with its own folder as the working directory, and the
script's stdout is put in `state/startup/<agent>/resident.txt` (written beside it and renamed, so a reader never sees half
a file). They run only when due.py says so: when the update took a new commit into a repository, or the agent's output
is missing or an hour old. A script that exits non-zero, cannot be started or runs past TIMEOUT_S leaves
a file whose first line says so and nothing of what the file held before.
"""
import os
import signal
import subprocess
import time
from pathlib import Path

from agent_platform.core.platform import Platform
from agent_platform.update._internal import due
from agent_platform.update._internal.timeline import Timeline

AGENTS_DIR = "agents"
SCRIPT = ".tooling/startup/resident-checks.sh"
OUTPUT_DIR = "state/startup"
OUTPUT_FILE = "resident.txt"
FAILED_PREFIX = "resident_checks: failed"
# A stage of the timing log is named for the agent it ran for.
STAGE_PREFIX = "resident-checks:"
# A script that hangs would keep the update's lock, and every repository's update would stop behind it.
TIMEOUT_S = 300
# How much of a failed script's stderr follows the failure line.
STDERR_TAIL = 500


def run_due(platform: Platform, timeline: Timeline, *, pulled: bool) -> int:
    """Run the checks of every agent that is due, one after another, and return the failures (outputs not written).

    The seconds of each agent go into `timeline` as a stage named for it. A script that failed adds a line, not a failure:
    the agent reads that from the first line of its file.
    """
    failures = 0
    for agent in _agents_with_script(platform):
        output = platform.root / OUTPUT_DIR / agent.name / OUTPUT_FILE
        if not due.is_due(pulled=pulled, output_age_s=_age_s(output)):
            continue
        with timeline.measure(None, f"{STAGE_PREFIX}{agent.name}"):
            text, reason = _run_script(platform, agent)
            written = _write_output(output, text)
        if written:
            failures += 1
            timeline.add([f"failed  {AGENTS_DIR}/{agent.name}: resident.txt not written: {written}"])
        elif reason:
            timeline.add([f"skip    {AGENTS_DIR}/{agent.name}: resident checks failed ({reason})"])
    return failures


def _agents_with_script(platform: Platform) -> list[Path]:
    """The folders under `agents/` that hold an executable script, in name order."""
    root = platform.root / AGENTS_DIR
    if not root.is_dir():
        return []
    return [folder for folder in sorted(root.iterdir())
            if (folder / SCRIPT).is_file() and os.access(folder / SCRIPT, os.X_OK)]


def _age_s(path: Path) -> float | None:
    """Seconds since the file was written, or None when there is none."""
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return None


def _run_script(platform: Platform, agent: Path) -> tuple[str, str | None]:
    """Run the agent's script and return the text for its file and why it failed (None when it did not).

    The script runs in a group of its own, so that what it started goes with it when TIMEOUT_S ends it.
    """
    try:
        process = subprocess.Popen([str(agent / SCRIPT)], cwd=agent, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, start_new_session=True,
                                   env={**os.environ, "AGENT_PLATFORM_ROOT": str(platform.root)})
    except OSError as error:
        return _failed(f"cannot start: {error}", ""), f"cannot start: {error}"
    try:
        stdout, stderr = process.communicate(timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        reason = f"still running after {TIMEOUT_S:g} s, stopped"
        return _failed(reason, ""), reason
    if process.returncode != 0:
        reason = f"exit {process.returncode}"
        return _failed(reason, stderr), reason
    return stdout, None


def _failed(reason: str, stderr: str) -> str:
    """The text of a file for a script that failed: the failure line, then the end of its stderr."""
    tail = stderr.strip()[-STDERR_TAIL:]
    return f"{FAILED_PREFIX} ({reason})\n" + (f"{tail}\n" if tail else "")


def _write_output(path: Path, text: str) -> str | None:
    """Put `text` in `path` through a file beside it and a rename; None, or why it could not be written."""
    temporary = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    except OSError as error:
        return str(error)
    return None
