"""The record of a sharing: what is needed to finish it or to take it back.

Called by sharing. It is written before the first change of each run, so a run that stops anywhere leaves enough
to run again in either direction.
"""
import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

RECORD_FILE = "state/platform/shared-records.json"
SEPARATE = "separate"
SHARING = "sharing"
SHARED = "shared"
UNSHARING = "unsharing"


@dataclass
class SharingRecord:
    """Where one machine's two record folders are on the way between separate and shared."""

    stage: str = SEPARATE
    holder: str = ""
    linked: str = ""
    # The linked folder's permissions, given back to the folder that taking the link away makes.
    mode: int = 0o700
    moves: list[str] = field(default_factory=list)
    same: list[str] = field(default_factory=list)
    dirs: list[str] = field(default_factory=list)
    # Kept through a taking back: the copies stay until a person removes them.
    backups: list[str] = field(default_factory=list)

    def add(self, moves: list[str], same: list[str], dirs: list[str]) -> None:
        """Add what another run found to what earlier runs of the same sharing moved."""
        self.moves = sorted({*self.moves, *moves})
        self.same = sorted({*self.same, *same})
        self.dirs = sorted({*self.dirs, *dirs})


def load_record(root: Path) -> SharingRecord:
    """This machine's record (a separate one when it has none)."""
    path = root / RECORD_FILE
    return SharingRecord(**json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else SharingRecord()


def save_record(root: Path, record: SharingRecord) -> None:
    """Write the record in one step, readable by its owner only (it lists every conversation's file name)."""
    path = root / RECORD_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(asdict(record), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)
