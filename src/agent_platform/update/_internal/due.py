"""Whether an agent's machine-state checks are due after an update: a calculation only, with no file or command touched.

Called by resident_checks.py. The checks measure the whole machine, so they are not run on every update: a run every
10 minutes would be 144 measurements a day, more than the agents' own startups made.
"""

# Output older than this is measured again even when no commit came in.
MAX_AGE_S = 60 * 60


def is_due(*, pulled: bool, output_age_s: float | None) -> bool:
    """Whether the checks run now: a repository took a new commit, or the output is missing (`None`) or too old."""
    return pulled or output_age_s is None or output_age_s > MAX_AGE_S
