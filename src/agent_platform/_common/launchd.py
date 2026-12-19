"""Talk about launchd the way every step does: the user's domain, what `launchctl print` says, and loading and unloading a service.

Used by cutover, check and update; the only things it runs are the launchctl commands it is handed.
"""
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path


class LaunchdError(RuntimeError):
    """launchd did not do what was asked; the message says what and what it answered."""


@dataclass(frozen=True)
class Waits:
    """How long to wait for launchd, in seconds."""

    # bootout returns before a service with open terminals has left launchd; the home client took about 3 s, and a
    # bootstrap of the same label in that time fails.
    stop_s: float = 30.0
    # A started service must be seen running within start_s, and still running as the same process settle_s later:
    # a service that fails on its first request or a missing file exits within seconds of starting.
    start_s: float = 30.0
    settle_s: float = 5.0
    look_s: float = 0.5


def domain() -> str:
    """The user's launchd domain, where LaunchAgents run."""
    return f"gui/{os.getuid()}"


def print_fields(text: str) -> dict[str, str]:
    """The top-level `name = value` lines of `launchctl print` (nested blocks are left out)."""
    fields = {}
    for line in text.splitlines():
        if line.startswith("\t") and not line.startswith("\t\t") and " = " in line:
            name, value = line.strip().split(" = ", 1)
            fields.setdefault(name, value)
    return fields


def is_loaded(launchctl: str, label: str) -> bool:
    """Whether launchd lists the service (`launchctl print` exits 113 for one it does not know)."""
    return subprocess.run([launchctl, "print", f"{domain()}/{label}"], capture_output=True).returncode == 0


def running_pid(launchctl: str, label: str) -> int | None:
    """The process id of a running service, from `launchctl print`; None when it is not running."""
    done = subprocess.run([launchctl, "print", f"{domain()}/{label}"], capture_output=True, text=True)
    fields = print_fields(done.stdout) if done.returncode == 0 else {}
    pid = fields.get("pid", "")
    return int(pid) if fields.get("state") == "running" and pid.isdigit() else None


def bootout(launchctl: str, label: str, *, wait_s: float, look_s: float) -> None:
    """Take a service out of the user's domain and return once launchd no longer lists it.

    A service that was not loaded counts as stopped, so bootout's own exit status is not looked at.
    """
    subprocess.run([launchctl, "bootout", f"{domain()}/{label}"], capture_output=True, text=True)
    deadline = time.monotonic() + wait_s
    while is_loaded(launchctl, label):
        if time.monotonic() > deadline:
            raise LaunchdError(f"still loaded {wait_s:g} s after bootout")
        time.sleep(look_s)


def wait_until_exited(pid: int | None, *, wait_s: float, look_s: float) -> None:
    """Return once the process `pid` has ended; at once for None (nothing was running).

    launchd stops listing a service when its job ends, but a process that is slow to end, as a server shutting down
    under load is, can still hold its port; a new instance started before it is gone cannot take the port.
    """
    deadline = time.monotonic() + wait_s
    while pid is not None and _is_running(pid):
        if time.monotonic() > deadline:
            raise LaunchdError(f"process {pid} still running {wait_s:g} s after bootout")
        time.sleep(look_s)


def bootstrap(launchctl: str, plist_path: Path) -> None:
    """Load the plist into the user's domain."""
    done = subprocess.run([launchctl, "bootstrap", domain(), str(plist_path)], capture_output=True, text=True)
    if done.returncode != 0:
        raise LaunchdError(f"exited {done.returncode}: {done.stderr.strip()[-300:]}")


def wait_until_running(launchctl: str, label: str, waits: Waits) -> None:
    """Return once the service runs, and still runs as the same process `settle_s` later."""
    deadline = time.monotonic() + waits.start_s
    while (pid := running_pid(launchctl, label)) is None:
        if time.monotonic() > deadline:
            raise LaunchdError(f"not running {waits.start_s:g} s after it was started")
        time.sleep(waits.look_s)
    time.sleep(waits.settle_s)
    if running_pid(launchctl, label) != pid:
        raise LaunchdError(f"process {pid} did not stay up for {waits.settle_s:g} s")


def _is_running(pid: int) -> bool:
    """Whether a process with this id exists (one of another user counts too)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
