"""Decide which steps a checkout needs after it moved, from the files that changed, and which command says a service is busy.

Called by update.py and service_reload.py; it reads no file and runs nothing, so the tests call it directly.
"""
from agent_platform.core.manifest import Manifest, RepoEntry, ServiceEntry

SYNC_ENV = "sync-env"
PREPARE = "prepare"
ACTIVATE = "activate"
RESTART = "restart"
# The order the steps must run in: the environment before what is built in it, both before the repository's own
# activation, and that before the restart.
ORDER = (SYNC_ENV, PREPARE, ACTIVATE, RESTART)
# The start of the step that prepares and restarts one service with its own `restart_on`; its label follows. These run
# last, so that a program that does not compile keeps nothing else from running.
SERVICE_PREFIX = "service:"
# The files whose change means the tool's environment no longer matches.
ENV_FILES = ("pyproject.toml", "uv.lock")


def steps_after(repo: RepoEntry, changed: list[str], *, services: list[ServiceEntry]) -> list[str]:
    """The steps a change of `changed` (paths relative to the checkout) asks of `repo`, whose resident services are
    `services`, in the order they run."""
    if not changed:
        return []
    steps = []
    if repo.env and any(path in ENV_FILES for path in changed):
        steps.append(SYNC_ENV)
    if repo.prepare:
        steps.append(PREPARE)
    if repo.activate:
        steps.append(ACTIVATE)
    if any(not service.restarts_alone() for service in services) and any(_restarts(repo, path) for path in changed):
        steps.append(RESTART)
    steps += [SERVICE_PREFIX + service.label for service in services
              if any(_under(path, prefix) for path in changed for prefix in service.restart_on)]
    return steps


def restarted_by(step: str, services: list[ServiceEntry]) -> list[ServiceEntry]:
    """The services a step takes down: none for a step that restarts nothing, or for a service no longer declared."""
    if step == RESTART:
        return [service for service in services if not service.restarts_alone()]
    return [service for service in services if step == SERVICE_PREFIX + service.label]


def hold_for(service: ServiceEntry, manifest: Manifest) -> tuple[str, ...]:
    """The command that says the service is busy: its own `hold_restart`, else its repository's (empty: never busy)."""
    if service.hold_restart:
        return service.hold_restart
    return next((repo.hold_restart for repo in manifest.repos if repo.name == service.tool), ())


def merged(owed: list[str], new: list[str]) -> list[str]:
    """The steps still owed from an earlier run together with the new ones, each once, in the order they run."""
    alone = [step for step in dict.fromkeys([*owed, *new]) if step.startswith(SERVICE_PREFIX)]
    return [step for step in ORDER if step in owed or step in new] + alone


def _restarts(repo: RepoEntry, path: str) -> bool:
    """Whether a change of `path` restarts the tool: it lies under `restart_on` and not under `restart_ignore`."""
    return (any(_under(path, prefix) for prefix in repo.restart_on)
            and not any(_under(path, prefix) for prefix in repo.restart_ignore))


def _under(path: str, prefix: str) -> bool:
    """Whether `path` is the file `prefix` names or lies in the folder it names (`backend/` or `backend`)."""
    folder = prefix.rstrip("/")
    return path == folder or path.startswith(folder + "/")
