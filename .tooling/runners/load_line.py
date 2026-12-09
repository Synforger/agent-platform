"""Read the state of the machine's load line, which a watcher outside the repository writes every minute.

Called by run_bats.py. The file is `<platform root>/state/platform/load-line.json`, and its `state` is `under`,
`narrow` or `stop`; this file only reads it, and a machine without the file reads as having no line.
"""

from __future__ import annotations

import json
from pathlib import Path

LOAD_LINE_FILE = Path("state/platform/load-line.json")
KNOWN_STATES = frozenset({"under", "narrow", "stop"})


def read_line_state(platform_root: Path) -> str | None:
    """The line's state, or None when there is no file, it cannot be read, or its state is none of the known ones."""
    try:
        document = json.loads((platform_root / LOAD_LINE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    state = document.get("state") if isinstance(document, dict) else None
    return state if state in KNOWN_STATES else None
