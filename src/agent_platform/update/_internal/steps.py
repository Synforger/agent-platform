"""Decide which steps a checkout needs after it moved, from the files that changed.

Called by update.py; it reads no file and runs nothing, so the tests call it directly.
"""
from agent_platform.core.manifest import RepoEntry

SYNC_ENV = "sync-env"
PREPARE = "prepare"
RESTART = "restart"
# The order the steps must run in: the environment before what is built in it, both before the restart.
ORDER = (SYNC_ENV, PREPARE, RESTART)
# The files whose change means the tool's environment no longer matches.
ENV_FILES = ("pyproject.toml", "uv.lock")


def steps_after(repo: RepoEntry, changed: list[str], *, has_services: bool) -> list[str]:
    """The steps a change of `changed` (paths relative to the checkout) asks of `repo`, in the order they run."""
    if not changed:
        return []
    steps = []
    if repo.env and any(path in ENV_FILES for path in changed):
        steps.append(SYNC_ENV)
    if repo.prepare:
        steps.append(PREPARE)
    if has_services and any(_restarts(repo, path) for path in changed):
        steps.append(RESTART)
    return steps


def merged(owed: list[str], new: list[str]) -> list[str]:
    """The steps still owed from an earlier run together with the new ones, each once, in the order they run."""
    return [step for step in ORDER if step in owed or step in new]


def _restarts(repo: RepoEntry, path: str) -> bool:
    """Whether a change of `path` restarts the tool: it lies under `restart_on` and not under `restart_ignore`."""
    return (any(_under(path, prefix) for prefix in repo.restart_on)
            and not any(_under(path, prefix) for prefix in repo.restart_ignore))


def _under(path: str, prefix: str) -> bool:
    """Whether `path` is the file `prefix` names or lies in the folder it names (`backend/` or `backend`)."""
    folder = prefix.rstrip("/")
    return path == folder or path.startswith(folder + "/")
