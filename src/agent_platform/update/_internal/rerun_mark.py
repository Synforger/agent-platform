"""The mark that asks `platform update` for one more run, and the look at whether it came during a run.

A change merged while a run is already going may have been missed by that run's fetch, and a `kickstart` of a running
service does nothing. So whoever kicks the update (the merge's landing step on this machine, `tabs peer-update` on the
other one) first creates this file or sets its modification time to now. Called by update.py.
"""
from agent_platform.core.platform import Platform

MARK_FILE = "state/platform/update-rerun"


def requested_since(platform: Platform, since_s: float) -> float | None:
    """The mark's modification time (seconds since the epoch) when it is newer than `since_s`, the start of a run; None
    when there is no mark or it is not newer."""
    try:
        modified_s = (platform.root / MARK_FILE).stat().st_mtime
    except OSError:
        return None
    return modified_s if modified_s > since_s else None
