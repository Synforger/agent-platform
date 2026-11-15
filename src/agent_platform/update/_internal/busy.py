"""Ask a `hold_restart` command whether a tool is busy.

Called by update.py and service_reload.py.
"""
import subprocess
from pathlib import Path


def is_busy(command: tuple[str, ...], cwd: Path) -> bool:
    """Whether the command exits 0 (busy). A command that cannot be started counts as busy: nothing is known, so wait."""
    try:
        return subprocess.run(list(command), cwd=cwd, capture_output=True).returncode == 0
    except OSError:
        return True
