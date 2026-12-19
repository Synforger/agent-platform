"""A heavy bundle the guard stopped, and the two files that remember it: the log of stops and resumes, and the list of what is stopped now.

Called by memory_guard.py. `stopped.jsonl` is the record that lets a test the wall clock cut short be read as "stopped, run it
again"; `held.json` is what the guard reads when it starts, so a guard that was restarted or died still lets go of the
processes it stopped. The log is cut by the rule of the services' logs (update/log_rotation.py).
"""
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

from agent_platform.update import log_rotation

STATE_DIR = "state/platform/memguard"
LOG_FILE = "stopped.jsonl"
HELD_FILE = "held.json"
# About 300 bytes a line, a few lines a stop: 1 MB holds months of them.
MAX_LOG_BYTES = 1024 * 1024
KEPT_PIECES = 3


@dataclass(frozen=True)
class HeldBundle:
    """A bundle stopped: the claim's command (`root_pid`), its label and tab, when the claim began, and the id and start
    time of every process that was stopped, which says on resuming whether the id is still that process."""

    root_pid: int
    label: str
    sid: str
    started_at: float
    members: dict[int, str]


def append_log(root: Path, event: dict) -> None:
    """Add one line to `stopped.jsonl`; a log that cannot be written does not stop the guard."""
    path = root / STATE_DIR / LOG_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        log_rotation.rotate(path, max_bytes=MAX_LOG_BYTES, kept_pieces=KEPT_PIECES)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError:
        # The stop itself is already done; the line is what is lost.
        pass


def save_held(root: Path, held: list[HeldBundle]) -> None:
    """Write the list of what is stopped, whole or not at all."""
    path = root / STATE_DIR / HELD_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps([asdict(each) for each in held]), encoding="utf-8")
    os.replace(temporary, path)


def load_held(root: Path) -> list[HeldBundle]:
    """The bundles the last guard left stopped; empty when there is no list or it cannot be read."""
    try:
        listed = json.loads((root / STATE_DIR / HELD_FILE).read_text(encoding="utf-8"))
        return [HeldBundle(root_pid=each["root_pid"], label=each["label"], sid=each["sid"],
                           started_at=each["started_at"], members={int(pid): started for pid, started in each["members"].items()})
                for each in listed]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []
