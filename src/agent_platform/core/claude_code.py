"""Where Claude Code keeps what it knows about each project folder, and whether it trusts one.

Used by the cutover, which carries that state to a moved checkout, and by check, which names a moved
checkout Claude Code would not trust. Claude Code keys the state by the folder's real path, so a checkout
that moves is a folder it has never seen: a session started there stops at the question whether to trust it.
"""
import json
import os
from pathlib import Path

from agent_platform.core.platform import Platform

STATE_NAME = ".claude.json"
DEFAULT_CONFIG_DIR = ".claude"
TRUST_KEY = "hasTrustDialogAccepted"


def state_file(platform: Platform, config_dir: str) -> Path | None:
    """The state file of one Claude Code config folder, or None when there is none.

    With CLAUDE_CONFIG_DIR set, the file sits inside that folder; the default folder ~/.claude keeps it
    beside itself, in the home.
    """
    folder = platform.in_home(config_dir)
    candidates = [folder / STATE_NAME]
    if folder == platform.home / DEFAULT_CONFIG_DIR:
        candidates.append(platform.home / STATE_NAME)
    return next((path for path in candidates if path.is_file()), None)


def load_state(path: Path) -> dict:
    """A state file's content."""
    return json.loads(path.read_text(encoding="utf-8"))


def save_state(path: Path, state: dict) -> None:
    """Write a state file in one step, keeping its permissions (it can hold account details)."""
    temporary = path.with_name(path.name + ".platform-tmp")
    temporary.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(temporary, path.stat().st_mode & 0o777)
    temporary.replace(path)


def is_trusted(state: dict, folder: Path) -> bool:
    """Whether Claude Code starts in `folder` without asking to trust it (trusting a folder covers those under it)."""
    projects = state.get("projects", {})
    return any(projects.get(str(path), {}).get(TRUST_KEY) for path in (folder, *folder.parents))
