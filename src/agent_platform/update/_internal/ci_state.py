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


def newest_of_each_name(runs: list[dict]) -> list[dict]:
    """The newest run (= the highest id, which GitHub hands out in order) of each check name, in the order given.

    A run without a name stands on its own."""
    newest: dict[str, dict] = {}
    for run in runs:
        name = run.get("name")
        if name is not None and (name not in newest or (run.get("id") or 0) > (newest[name].get("id") or 0)):
            newest[name] = run
    return [run for run in runs if run.get("name") is None or newest[run["name"]] is run]


def summarize(payload: dict) -> tuple[str, str]:
    """The answer and a short reason from GitHub's `check-runs` reply for a commit.

    Only the newest run of each name counts (= the one GitHub shows for the commit): a run cancelled by a later push
    or a re-run is replaced by the run that came after it. Green only when there is at least one run and the newest of
    every name has finished with a green conclusion. A commit with no run yet is not known: Actions may not have
    started, or the repository may have none.
    """
    runs = newest_of_each_name(payload.get("check_runs") or [])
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
