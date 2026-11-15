"""Ask a `hold_restart` command whether a tool is busy.

Called by update.py and service_reload.py.
"""
import subprocess
from pathlib import Path

# A hold command that does not answer in this time counts as busy, like one that cannot be started.
HOLD_TIMEOUT_S = 30


def is_busy(command: tuple[str, ...], cwd: Path) -> bool:
    """Whether the command exits 0 (busy). A command that cannot be started or does not answer counts as busy: nothing is known, so wait."""
    try:
        return subprocess.run(list(command), cwd=cwd, capture_output=True, timeout=HOLD_TIMEOUT_S).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return True
