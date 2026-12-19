"""What `platform update` keeps in state/platform/update.json: per repository what it still owes, per service what happened to its plist,
and per link or command in the home why update left it as it is.

Written by update.py and by `platform rollback`, which takes services out, and read by `platform check`, so all see
one shape. An older file that holds only the repositories is read as the `repos` part.
"""
import json

from agent_platform.core.platform import Platform

RECORD_FILE = "state/platform/update.json"
# Another job fetching the same checkout at the same moment (such as a build of the iPhone app from a worktree)
# can make one fetch fail on a ref lock. Count a fetch as failed only when it fails this many runs in a row.
FETCH_FAILURES_ALLOWED = 3
# A service's state after its first plist was put in and loaded. It is here since the cutover's rollback reads it too.
INSTALLED = "installed"


def load(platform: Platform) -> dict:
    """The record of earlier runs: `{"repos": {name: ...}, "services": {label: ...}, "entry_points": {path: reason}}`
    (each empty when there is none)."""
    path = platform.root / RECORD_FILE
    if not path.is_file():
        return {"repos": {}, "services": {}, "entry_points": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if "repos" not in data and "services" not in data:
        return {"repos": data, "services": {}, "entry_points": {}}
    return {"repos": data.get("repos", {}), "services": data.get("services", {}),
            "entry_points": data.get("entry_points", {})}


def save(platform: Platform, record: dict) -> None:
    """Write the record for the next run (and for anyone checking why a machine is behind)."""
    path = platform.root / RECORD_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
