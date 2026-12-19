"""Start each agent's machine-state checks after an update, without waiting for them.

Called by update.py while it holds the update's lock. An agent that ships an executable
`.tooling/startup/resident-checks.sh` gets it run with its own folder as the working directory, in a process of its own
(resident_run.py) that the update starts and does not wait for: the script can take minutes, and the update's lock and
the repositories behind it must not wait on that. The process puts the script's stdout in
`state/startup/<agent>/resident.txt`. The checks are started only when due.py says so: when the update took a new commit
into a repository, or the agent's output is missing or an hour old. While a process of an agent is still running, which
its pid file in the same folder says (the process writes it as it starts), no second one is started. A script that
exits non-zero, cannot be started or runs past TIMEOUT_S leaves a file whose first line says so and nothing of what the
file held before. A script that is there but has no execute permission is not run, and the file's first line says that
(`resident_checks: failed (not executable: <path>)`), so that the agent's startup shows it in red instead of nothing.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

from agent_platform.core.platform import Platform
from agent_platform.update import resident_run
from agent_platform.update._internal import due, running_pid
from agent_platform.update._internal.timeline import Timeline

AGENTS_DIR = "agents"
SCRIPT = ".tooling/startup/resident-checks.sh"
OUTPUT_DIR = "state/startup"
OUTPUT_FILE = "resident.txt"
PID_FILE = "resident.pid"
# A stage of the timing log is named for the agent it was started for.
STAGE_PREFIX = "resident-checks:"
# A script that hangs would keep its pid file, and the checks of that agent would never start again.
TIMEOUT_S = 300


def run_due(platform: Platform, timeline: Timeline, *, pulled: bool) -> int:
    """Start the checks of every agent that is due and not already running, and return the failures (processes that
    could not be started).

    The seconds each start took go into `timeline` as a stage named for the agent, and a line says it started.
    """
    failures = 0
    for agent in _agents_with_script(platform):
        folder = platform.root / OUTPUT_DIR / agent.name
        output = folder / OUTPUT_FILE
        if not os.access(agent / SCRIPT, os.X_OK):
            _say_not_executable(agent, output, timeline)
            continue
        if not due.is_due(pulled=pulled, output_age_s=_age_s(output)):
            continue
        if running_pid.is_alive(folder / PID_FILE):
            continue
        with timeline.measure(None, f"{STAGE_PREFIX}{agent.name}"):
            started = _start(platform, agent, folder)
        if started:
            failures += 1
            timeline.add([f"failed  {AGENTS_DIR}/{agent.name}: resident checks not started: {started}"])
        else:
            timeline.add([f"started {AGENTS_DIR}/{agent.name}: resident checks"])
    return failures


def _agents_with_script(platform: Platform) -> list[Path]:
    """The folders under `agents/` that hold the script, executable or not, in name order."""
    root = platform.root / AGENTS_DIR
    if not root.is_dir():
        return []
    return [folder for folder in sorted(root.iterdir()) if (folder / SCRIPT).is_file()]


def _say_not_executable(agent: Path, output: Path, timeline: Timeline) -> None:
    """Make the agent's output file say its script cannot be run, and add a line the first time it does (not at every run)."""
    text = resident_run.failed_text(f"not executable: {agent / SCRIPT}", "")
    try:
        already = output.read_text(encoding="utf-8") == text
    except OSError:
        already = False
    if already:
        return
    written = resident_run.write_output(output, text)
    detail = f"; {output} could not be written: {written}" if written else ""
    timeline.add([f"failed  {AGENTS_DIR}/{agent.name}: resident checks not run: {agent / SCRIPT} is not executable{detail}"])


def _age_s(path: Path) -> float | None:
    """Seconds since the file was written, or None when there is none."""
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return None


def _with_package_on_path() -> dict[str, str]:
    """The environment of the update with the folder holding this package on PYTHONPATH: `bin/platform` puts it on
    sys.path of its own process only, so a process started with `-m` would not find the package."""
    source = str(Path(resident_run.__file__).resolve().parents[2])
    inherited = os.environ.get("PYTHONPATH")
    return {**os.environ, "PYTHONPATH": f"{source}{os.pathsep}{inherited}" if inherited else source}


def _start(platform: Platform, agent: Path, folder: Path) -> str | None:
    """Start the process that runs the agent's checks, cut from the update's streams and session; None, or why it could
    not be started."""
    command = [sys.executable, "-m", resident_run.__name__, "--agent", str(agent), "--script", str(agent / SCRIPT),
               "--output", str(folder / OUTPUT_FILE), "--pid-file", str(folder / PID_FILE),
               "--root", str(platform.root), "--timeout", str(TIMEOUT_S)]
    try:
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, env=_with_package_on_path())
    except OSError as error:
        return str(error)
    return None
