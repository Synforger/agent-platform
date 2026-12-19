"""The claims heavy runs leave in state/platform/heavy-claims/: which command of which tab holds a place.

Called by memory_guard.py to find the heavy bundles. A claim is `<pid>.json`, written by the runners and removed when
the command ends; it holds the command's `pid`, the `started` time (ISO 8601), a `label`, and the tab it came from
as `sid` (`pwa_sid` is read too). A key a runner does not write is read as empty. Nothing here writes a claim.
"""
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

CLAIMS_DIR = "state/platform/heavy-claims"
CLAIM_SUFFIX = ".json"


@dataclass(frozen=True)
class HeavyClaim:
    """One claim: the command's id, what it is called, the tab it came from and when it started (seconds since the epoch)."""

    pid: int
    label: str
    sid: str
    started_at: float


def read_claims(root: Path) -> list[HeavyClaim]:
    """The claims under `root`, in no order; one that cannot be read is left out."""
    claims = []
    for path in (root / CLAIMS_DIR).glob(f"*{CLAIM_SUFFIX}"):
        claim = _read(path)
        if claim is not None:
            claims.append(claim)
    return claims


def _read(path: Path) -> HeavyClaim | None:
    """One claim file, or None when it is gone or is not a claim."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        modified_at = path.stat().st_mtime
    except (OSError, ValueError):
        return None
    pid = data.get("pid") if isinstance(data, dict) else None
    if type(pid) is not int or pid <= 1:
        return None
    return HeavyClaim(pid=pid, label=str(data.get("label") or f"pid {pid}"),
                      sid=str(data.get("sid") or data.get("pwa_sid") or ""),
                      started_at=_started_at(data.get("started"), modified_at))


def _started_at(text: object, fallback: float) -> float:
    """The claim's start as seconds since the epoch; `fallback` (when the file was written) for a time that is not one."""
    try:
        return datetime.fromisoformat(str(text)).timestamp()
    except ValueError:
        return fallback
