"""Stop the client's resident services while record folders change, and start them again.

Called by sharing. The client wakes tabs, which starts Claude Code, so it stays stopped for that while; left
stopped, it would take the operator's way in to the tabs with it.
"""
import signal
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from agent_platform._common import launchd
from agent_platform.core.manifest import Manifest
from agent_platform.core.platform import Platform

CLIENT_TOOL = "claude-pwa-client"
# What a closed terminal, Ctrl-C and a plain kill send.
STOP_SIGNALS = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)


def plists(manifest: Manifest, platform: Platform) -> dict[str, Path]:
    """Where the plist of each resident service of the client sits, by label, installed or not."""
    return {service.label: platform.in_home(f"Library/LaunchAgents/{service.label}.plist")
            for service in manifest.services if service.tool == CLIENT_TOOL and service.keep_alive}


def missing(services: dict[str, Path]) -> list[str]:
    """The refusal for each service that cannot be stopped and started, having no plist."""
    return [f"no plist to stop and start the client with: {plist}"
            for plist in services.values() if not plist.is_file()]


def how_to_start(services: dict[str, Path], launchctl: str) -> list[str]:
    """A line with the command for each installed service that is not loaded."""
    return [f"the client is stopped; to start it: launchctl bootstrap {launchd.domain()} {plist}"
            for label, plist in services.items() if plist.is_file() and not launchd.is_loaded(launchctl, label)]


def start(services: dict[str, Path], launchctl: str, waits: launchd.Waits) -> None:
    """Start the services that are not loaded, and return once each one runs."""
    failed = []
    for label, plist in services.items():
        try:
            if not launchd.is_loaded(launchctl, label):
                launchd.bootstrap(launchctl, plist)
            launchd.wait_until_running(launchctl, label, waits)
        except launchd.LaunchdError as error:
            failed.append(f"{label} did not start ({error}): launchctl bootstrap {launchd.domain()} {plist}")
    if failed:
        raise launchd.LaunchdError("; ".join(failed))


@contextmanager
def stopped(services: dict[str, Path], launchctl: str, waits: launchd.Waits) -> Iterator[None]:
    """Stop the services, and start them again however the work ends."""
    # Cut short, the work would leave them stopped. The programs started meanwhile inherit the ignoring.
    earlier = {number: signal.signal(number, signal.SIG_IGN) for number in STOP_SIGNALS}
    try:
        try:
            for label in services:
                launchd.bootout(launchctl, label, wait_s=waits.stop_s, look_s=waits.look_s)
            yield
        finally:
            start(services, launchctl, waits)
    finally:
        for number, handler in earlier.items():
            signal.signal(number, handler)
