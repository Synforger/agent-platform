"""Read GitHub's check runs of a commit as one answer: green, red, still running, or not known.

Called by gate.py; it reads no file and runs nothing, so the tests call it directly.
"""
import re

GREEN = "success"
RED = "failure"
PENDING = "pending"
UNKNOWN = "unknown"

_GREEN_CONCLUSIONS = ("success", "skipped", "neutral")
_SLUG = re.compile(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$")


def slug(url: str) -> str | None:
    """`owner/name` of a GitHub clone URL (ssh or https), or None for any other URL."""
    found = _SLUG.search(url)
    return found.group(1) if found else None


def summarize(payload: dict) -> tuple[str, str]:
    """The answer and a short reason from GitHub's `check-runs` reply for a commit.

    Green only when there is at least one run and every one has finished with a green conclusion. A commit with no
    run yet is not known: Actions may not have started, or the repository may have none.
    """
    runs = payload.get("check_runs") or []
    if not runs:
        return UNKNOWN, "no check runs on this commit yet"
    failed = [run.get("name", "?") for run in runs
              if run.get("status") == "completed" and run.get("conclusion") not in _GREEN_CONCLUSIONS]
    if failed:
        return RED, f"Actions failed: {', '.join(failed)}"
    running = [run.get("name", "?") for run in runs if run.get("status") != "completed"]
    if running:
        return PENDING, f"Actions still running: {', '.join(running)}"
    return GREEN, f"Actions green ({len(runs)} runs)"
