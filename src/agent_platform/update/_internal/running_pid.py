"""The file that says a detached resident-checks process of an agent is running: its pid, and whether that pid is alive.

Called by resident_checks.py (which starts the process and reads the file to see whether one is already there) and by
resident_run.py (which removes the file when it ends). A reader that finds a pid no process holds treats the file as
left behind by a run that was killed.
"""
import os
from pathlib import Path


def is_alive(path: Path) -> bool:
    """Whether the file holds the pid of a running process; False when there is no file or it holds no pid."""
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return pid > 0


def save(path: Path, pid: int) -> None:
    """Put `pid` in the file, through a file beside it and a rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(f"{pid}\n", encoding="utf-8")
    os.replace(temporary, path)


def remove(path: Path, pid: int) -> None:
    """Remove the file when it still holds `pid`: a newer run that replaced it keeps its own."""
    try:
        if path.read_text(encoding="utf-8").strip() == str(pid):
            path.unlink()
    except OSError:
        pass
