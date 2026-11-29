"""Ask this machine's Tailscale what it has open: find its command and read `serve status --json`.

Called by check.py. It runs that one read-only command; nothing here opens or closes anything.
"""
import json
import shutil
import subprocess
from pathlib import Path

from agent_platform.check._internal.tailscale_openings import StatusError

COMMAND_NAME = "tailscale"
# The command inside the macOS app, which puts none on PATH by itself.
APP_COMMAND = Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale")
# It answered in 0.06 s with eight openings; the limit is over a hundred times that. `platform check` runs at every
# agent's startup, so a command that does not answer is given up on rather than waited for.
STATUS_TIMEOUT_S = 10
# How much of a failed command's error output is shown.
ERROR_TAIL = 300


def find_command() -> str | None:
    """The `tailscale` on PATH, else the macOS app's; None when this machine has neither."""
    found = shutil.which(COMMAND_NAME)
    if found:
        return found
    return str(APP_COMMAND) if APP_COMMAND.is_file() else None


def read(command: str) -> object:
    """What `<command> serve status --json` answers, parsed."""
    shown = f"{command} serve status --json"
    try:
        done = subprocess.run([command, "serve", "status", "--json"], capture_output=True, text=True,
                              timeout=STATUS_TIMEOUT_S)
    except OSError as error:
        raise StatusError(f"{shown} cannot be started: {error}") from error
    except subprocess.TimeoutExpired as error:
        raise StatusError(f"{shown} did not answer in {STATUS_TIMEOUT_S} s") from error
    if done.returncode != 0:
        # One line, since every problem is one.
        said = " ".join((done.stderr or done.stdout).split())[-ERROR_TAIL:]
        raise StatusError(f"{shown} exited {done.returncode}: {said}")
    try:
        return json.loads(done.stdout)
    except ValueError as error:
        raise StatusError(f"{shown} answered something that is not JSON") from error
