"""Turn what `platform update` recorded into the lines `platform check` prints.

Called by check.py; it reads no file and runs nothing, so the tests call it directly.
"""
from datetime import datetime

from agent_platform.update.record import FETCH_FAILURES_ALLOWED
from agent_platform.update.service_reload import FAILED, HELD, RELOAD_ACTION, WAITING

# Held back for a reason that needs someone (the head is red, or does not work on this machine) and for one that is
# only a wait or a choice. The values are update.py's HELD_* (the record's `held_back.why`).
_HELD_PROBLEMS = ("ci-red", "verify-failed", "activate-failed")


def problems(record: dict, repo_paths: dict[str, str], now: datetime) -> list[str]:
    """What needs someone: services waiting for a person or failed to install or reload, and fetches failing run
    after run."""
    lines = []
    for label, entry in record.get("services", {}).items():
        since = _since(entry, now)
        if entry.get("state") == WAITING:
            lines.append(f"service reload waiting for a person: {label} ({since}; {_why_waiting(entry)}; "
                         f"run `platform reload {label}` in front of the Mac)")
        elif entry.get("state") == FAILED:
            lines.append(f"service {entry.get('action', RELOAD_ACTION)} failed: {label} "
                         f"({entry.get('attempts', 1)} attempts, {since}: "
                         f"{entry.get('error', 'no reason recorded')})")
    for name, entry in record.get("repos", {}).items():
        path = repo_paths.get(name, name)
        if entry.get("fetch_failures", 0) >= FETCH_FAILURES_ALLOWED:
            lines.append(f"fetch failing: {path} ({_kinds(entry)}, {entry['fetch_failures']} runs in a row, "
                         f"{_since(entry, now, key='fetch_failing_since')}: {entry.get('error', 'no reason recorded')})")
        held = entry.get("held_back")
        if held and held.get("why") in _HELD_PROBLEMS:
            lines.append(f"repo not updated: {path} ({held['why']}, {_commit(held)}{_since(held, now)}: "
                         f"{held.get('detail', 'no reason recorded')})")
    return lines


def notes(record: dict, repo_paths: dict[str, str], now: datetime) -> list[str]:
    """What to read but not to fix: services whose reload waits while the tool is busy, repositories that wait or stand still."""
    lines = [f"service reload held: {label} ({_since(entry, now)})"
             for label, entry in record.get("services", {}).items() if entry.get("state") == HELD]
    for name, entry in record.get("repos", {}).items():
        held = entry.get("held_back")
        if not held or held.get("why") in _HELD_PROBLEMS:
            continue
        path = repo_paths.get(name, name)
        if held["why"] == "frozen":
            lines.append(f"repo frozen: {path} ({held.get('detail')}, {_since(held, now)})")
        else:
            lines.append(f"repo waiting: {path} ({held['why']}, {_commit(held)}{_since(held, now)}: {held.get('detail', '')})")
    return lines


def _kinds(entry: dict) -> str:
    """The kinds of failure in the streak: the one kind alone, or each kind with how many runs it took."""
    kinds = entry.get("fetch_kinds") or {entry.get("fetch_kind", "other"): entry["fetch_failures"]}
    return next(iter(kinds)) if len(kinds) == 1 else ", ".join(f"{kind} x{count}" for kind, count in kinds.items())


def _commit(held: dict) -> str:
    """`<7 digits>, ` for the commit a repository was held back on (nothing when there is none)."""
    return f"{held['commit'][:7]}, " if held.get("commit") else ""


def _why_waiting(entry: dict) -> str:
    """Why update does not reload this service itself."""
    if entry.get("reason") == "self":
        return "it is the job that runs update itself"
    return (f"macOS asks for permissions in the name of {entry.get('from') or 'an unknown program'}, "
            f"the declaration says {entry.get('to')}")


def _since(entry: dict, now: datetime, *, key: str = "since") -> str:
    """`N days, since DATE` for a recorded time (`today` within the first day); a note when none was recorded."""
    if not entry.get(key):
        return "no date recorded"
    began = datetime.fromisoformat(entry[key])
    days = (now - began).days
    return f"{'today' if days == 0 else f'{days} days'}, since {began.date().isoformat()}"
