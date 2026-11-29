"""Install each declared service's plist, and reload the services whose installed plist differs from the declaration.

Called by `platform update` at the end of every run, and by `platform reload` for a service that update leaves to a
person. A service whose plist is the same is not touched. On a switched-over machine update installs and starts a
service that has no plist yet, unless it is stopped on purpose or declares `launcher = false`. An installed one whose
program (the name macOS judges permissions by) changed, one that is the job running update itself, and one whose
`hold_restart` says it is busy are left. What was done or left is kept per label in the record's `services` part,
where `platform check` reads it.
"""
import hashlib
import os
import plistlib
from datetime import datetime
from pathlib import Path
from xml.parsers.expat import ExpatError

from agent_platform._common import launchd
from agent_platform.build import build
from agent_platform.build._internal import render
from agent_platform.core.manifest import Manifest, ServiceEntry
from agent_platform.core.platform import Platform
from agent_platform.cutover import cutover
from agent_platform.update._internal import busy, service_plan, steps
from agent_platform.update.record import INSTALLED

WAITING = "waiting"
HELD = "held"
RELOADED = "reloaded"
FAILED = "failed"
# What a failed attempt was, kept in its record: the first plist put in, or a plist replaced.
INSTALL_ACTION = "install"
RELOAD_ACTION = "reload"
# The record's key for a service whose installed plist still has to be loaded; kept while it waits or is held.
OWES_LOAD = "owes_load"
# The record's key for the contents the installed plist had when it last was what the declaration makes: an installed
# plist that is neither that nor the declaration's was changed by hand, and a reload drops the change.
ALIGNED = "aligned"
# The record's key for a held or waiting reload whose line already said that it would drop a change made by hand.
DROPS_HAND_EDIT = "drops_hand_edit"
# An install or a reload that fails is tried again on the next runs, since the cause may have been the moment. After
# this many failures for the same plist it waits for the declaration to change: every attempt to reload takes the
# service down.
RELOAD_ATTEMPTS_ALLOWED = 3


def reload_services(manifest: Manifest, platform: Platform, state: dict[str, dict], *, launchctl: str, uv: str,
                    waits: launchd.Waits) -> tuple[list[str], int]:
    """Install or reconcile every declared service that update may; return the lines of what was done and the failures.

    `state` is the record's `services` part and is updated in place.
    """
    declared = {service.label for service in manifest.services}
    for label in [label for label in state if label not in declared]:
        del state[label]
    lines: list[str] = []
    failures = 0
    for service in manifest.services:
        done, failed = _reconcile_service(service, manifest, platform, state, launchctl=launchctl, uv=uv,
                                          waits=waits, force=False)
        lines += done
        failures += failed
    return lines, failures


def reload_labels(labels: list[str], manifest: Manifest, platform: Platform, state: dict[str, dict], *,
                  launchctl: str, uv: str, waits: launchd.Waits) -> tuple[list[str], int]:
    """Reload the named services now, installing one that has no plist, whatever update would have left to a person
    (a new program name, a busy tool, `launcher = false`)."""
    by_label = {service.label: service for service in manifest.services}
    lines: list[str] = []
    failures = 0
    for label in labels:
        if label not in by_label:
            lines.append(f"failed  {label}: not a declared service")
            failures += 1
            continue
        done, failed = _reconcile_service(by_label[label], manifest, platform, state, launchctl=launchctl, uv=uv,
                                          waits=waits, force=True)
        lines += done or [f"same    {label}: the installed plist is what the declaration makes"]
        failures += failed
    return lines, failures


def is_switched_over(done_steps: set[str]) -> bool:
    """Whether a switch-over has started services on this machine, from the ids of the steps it has done."""
    return any(step.startswith("start:") for step in done_steps)


def hand_edited(manifest: Manifest, platform: Platform, state: dict[str, dict]) -> list[str]:
    """The labels whose installed plist holds a change made by hand, which the next reload drops.

    Read by `platform check` between the runs, so it compares with the staged plist and makes none.
    """
    labels = []
    for service in manifest.services:
        installed = platform.in_home(f"Library/LaunchAgents/{service.label}.plist")
        staged = platform.staged_dir() / "launchd" / f"{service.label}.plist"
        if installed.is_file() and staged.is_file() and service_plan.drops_hand_edit(
                _parse(installed.read_bytes()), _parse(staged.read_bytes()),
                state.get(service.label, {}).get(ALIGNED, "")):
            labels.append(service.label)
    return labels


def _reconcile_service(service: ServiceEntry, manifest: Manifest, platform: Platform, state: dict[str, dict], *,
                       launchctl: str, uv: str, waits: launchd.Waits, force: bool) -> tuple[list[str], int]:
    """One service: make its plist and install it, or compare it with the installed one and reload, leave or record."""
    label = service.label
    installed_path = platform.in_home(f"Library/LaunchAgents/{label}.plist")
    is_missing = not installed_path.is_file()
    if is_missing and force and service.stopped:
        state.pop(label, None)
        return [f"failed  {label}: not installed, since it is declared stopped ({service.stopped})"], 1
    if is_missing and not force and not _update_installs(service, platform):
        # A failed `platform reload` of it stays recorded, so check goes on saying why it is not installed.
        if service.stopped or state.get(label, {}).get("state") != FAILED:
            state.pop(label, None)
        return [], 0
    try:
        desired_bytes = build.stage_service(service, manifest, platform, uv).read_bytes()
    except (render.RenderError, OSError) as error:
        return [f"failed  {label}: plist not made: {error}"], 1
    if is_missing:
        return _install(service, installed_path, desired_bytes, state, launchctl=launchctl, waits=waits, force=force)
    installed_bytes = installed_path.read_bytes()
    desired = plistlib.loads(desired_bytes)
    installed = _parse(installed_bytes)
    digest = hashlib.sha256(desired_bytes).hexdigest()
    earlier = state.get(label, {})
    loaded = launchd.is_loaded(launchctl, label)
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    failed_before = earlier.get("state") == FAILED
    # The installed file then says nothing about what runs: a failed reload left the service not loaded, or could not
    # put the old plist back into launchd. Such a service is loaded again even when the file matches the declaration.
    owes_load = not service.stopped and (bool(earlier.get(OWES_LOAD)) or (failed_before and not loaded))
    difference = service_plan.compare(installed, desired)
    if difference == service_plan.SAME and not owes_load and not (force and failed_before):
        kept = earlier if earlier.get("state") in (RELOADED, INSTALLED) else {}
        state[label] = {**kept, ALIGNED: service_plan.content_key(desired)}
        return [], 0
    if _is_given_up(earlier, digest) and not force:
        return [], 0
    aligned = earlier.get(ALIGNED, "")
    drops_edit = service_plan.drops_hand_edit(installed, desired, aligned)
    carried = {ALIGNED: aligned} if aligned else {}
    if not force:
        left = _left_for_later(service, manifest, platform, difference, installed, desired, earlier, digest, now,
                               drops_edit=drops_edit)
        if left is not None:
            entry, line = left
            if owes_load:
                entry[OWES_LOAD] = True
            if drops_edit:
                entry[DROPS_HAND_EDIT] = True
            state[label] = {**entry, **carried}
            return ([line] if line else []), 0
    entry, line, failed = _reload(service, installed_path, desired_bytes, installed_bytes, digest, earlier, now,
                                  loaded=loaded, owes_load=owes_load, launchctl=launchctl, waits=waits)
    if not failed:
        carried = {ALIGNED: service_plan.content_key(desired)}
        if drops_edit:
            line += " (dropped a change made by hand to the installed plist)"
    state[label] = {**entry, **carried}
    return [line], failed


def _update_installs(service: ServiceEntry, platform: Platform) -> bool:
    """Whether update installs this service itself when it has no plist.

    macOS has already answered for the launcher's name, so nobody has to be in front of the Mac; a service with
    `launcher = false` asks in its own name. Before a switch-over the home is left as it is.
    """
    return service.launcher and not service.stopped and is_switched_over(cutover.done_steps(platform))


def _install(service: ServiceEntry, installed_path: Path, desired_bytes: bytes, state: dict[str, dict], *,
             launchctl: str, waits: launchd.Waits, force: bool) -> tuple[list[str], int]:
    """Put in the plist of a service that has none, load it and watch it; on a failure leave nothing installed.

    `hold_restart` is not asked: there is no run of the service to cut short.
    """
    label = service.label
    digest = hashlib.sha256(desired_bytes).hexdigest()
    earlier = state.get(label, {})
    if _is_given_up(earlier, digest) and not force:
        return [], 0
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    was_loaded = launchd.is_loaded(launchctl, label)
    step = "bootout"
    try:
        # launchd may hold the label although no plist is installed; only a person's reload takes that out.
        if was_loaded and force:
            launchd.bootout(launchctl, label, wait_s=waits.stop_s, look_s=waits.look_s)
            was_loaded = False
        step = "install"
        installed_path.parent.mkdir(parents=True, exist_ok=True)
        _replace(installed_path, desired_bytes)
        step = "bootstrap"
        launchd.bootstrap(launchctl, installed_path)
        step = "start"
        _watch_start(service, launchctl, waits)
    except (launchd.LaunchdError, OSError) as error:
        # From bootstrap on launchd may hold this plist. What it held before is not this run's to take out.
        may_be_loaded = step in ("bootstrap", "start") and not was_loaded
        note = _remove_install(label, installed_path, may_be_loaded=may_be_loaded, launchctl=launchctl, waits=waits)
        message = f"{step}: {error}{note}"
        state[label] = _failed_entry(INSTALL_ACTION, message, digest, earlier, now)
        return [f"failed  {label}: {message}"], 1
    state[label] = {"state": INSTALLED, "at": now,
                    ALIGNED: service_plan.content_key(plistlib.loads(desired_bytes))}
    return [f"install {label}"], 0


def _remove_install(label: str, installed_path: Path, *, may_be_loaded: bool, launchctl: str,
                    waits: launchd.Waits) -> str:
    """Undo a failed install: take the service out and remove its plist; return what to add to the failure message."""
    note = ""
    if may_be_loaded:
        try:
            launchd.bootout(launchctl, label, wait_s=waits.stop_s, look_s=waits.look_s)
        except (launchd.LaunchdError, OSError) as error:
            note = f" (and it could not be taken out of launchd: {error})"
    try:
        installed_path.unlink(missing_ok=True)
    except OSError as error:
        return f"{note} (and the plist could not be removed: {error})"
    return note or " (nothing is left installed)"


def _left_for_later(service: ServiceEntry, manifest: Manifest, platform: Platform, difference: str,
                    installed: dict | None, desired: dict, earlier: dict, digest: str,
                    now: str, *, drops_edit: bool) -> tuple[dict, str] | None:
    """The record entry and line for a service that update must not reload itself; None when it may.

    The line is empty when the service was already left for the same reason, so a long wait is said once. A change
    made by hand since then, which the reload would drop, is said again.
    """
    label = service.label
    edit_is_news = drops_edit and not earlier.get(DROPS_HAND_EDIT)
    warning = "; it drops a change made by hand to the installed plist: put it in the declaration" if drops_edit else ""
    reason = _needs_a_person(service, difference)
    if reason is not None:
        entry = {"state": WAITING, "reason": reason, "from": service_plan.program_name(installed),
                 "to": service_plan.program_name(desired), "desired_sha": digest}
        already = _same_wait(earlier, entry)
        entry["since"] = earlier["since"] if already else now
        what = (f"program name {entry['from'] or 'unknown'} -> {entry['to']}" if reason == "name"
                else "it is the job that runs update itself")
        line = f"waiting {label}: {what}; needs `platform reload {label}` in front of the Mac{warning}"
        return entry, line if edit_is_news or not already else ""
    hold = steps.hold_for(service, manifest)
    if hold and busy.is_busy(hold, _hold_directory(service, manifest, platform)):
        already = earlier.get("state") == HELD
        entry = {"state": HELD, "desired_sha": digest, "since": earlier["since"] if already else now}
        line = f"held    {label}: reload waits while `{' '.join(hold)}` says busy{warning}"
        return entry, line if edit_is_news or not already else ""
    return None


def _needs_a_person(service: ServiceEntry, difference: str) -> str | None:
    """`name` when macOS would ask for permissions again, `self` for update's own job, else None."""
    if difference == service_plan.NAME:
        return "name"
    # launchd passes the job's label down to everything the job starts, so this also names a job whose child runs update.
    return "self" if os.environ.get("XPC_SERVICE_NAME") == service.label else None


def _same_wait(earlier: dict, entry: dict) -> bool:
    """Whether the service was already waiting for the same reason and the same new program."""
    return (earlier.get("state") == WAITING and earlier.get("reason") == entry["reason"]
            and earlier.get("to") == entry["to"])


def _hold_directory(service: ServiceEntry, manifest: Manifest, platform: Platform) -> Path:
    """Where the hold command runs: its repository's checkout, else the platform root."""
    repo = next((repo for repo in manifest.repos if repo.name == service.tool), None)
    return platform.repo_dir(repo) if repo and platform.repo_dir(repo).is_dir() else platform.root


def _reload(service: ServiceEntry, installed_path: Path, desired_bytes: bytes, installed_bytes: bytes, digest: str,
            earlier: dict, now: str, *, loaded: bool, owes_load: bool, launchctl: str,
            waits: launchd.Waits) -> tuple[dict, str, int]:
    """Take the service out, put the new plist in, load it and watch it; on a failure put the old plist back."""
    label = service.label
    load_it = loaded or owes_load
    step = "bootout"
    try:
        if loaded:
            launchd.bootout(launchctl, label, wait_s=waits.stop_s, look_s=waits.look_s)
        step = "install"
        _replace(installed_path, desired_bytes)
        if load_it:
            step = "bootstrap"
            launchd.bootstrap(launchctl, installed_path)
            step = "start"
            _watch_start(service, launchctl, waits)
    except (launchd.LaunchdError, OSError) as error:
        # A keep_alive service that dies stays loaded, so from bootstrap on what launchd holds may be the new plist.
        new_may_be_loaded = owes_load or step in ("bootstrap", "start")
        note, is_back = _put_back(service, installed_path, installed_bytes, load_it=load_it,
                                  new_may_be_loaded=new_may_be_loaded, launchctl=launchctl, waits=waits)
        message = f"{step}: {error}{note}"
        entry = _failed_entry(RELOAD_ACTION, message, digest, earlier, now)
        if not is_back:
            entry[OWES_LOAD] = True
        return entry, f"failed  {label}: {message}", 1
    suffix = "" if load_it else " (not loaded, left as it was)"
    return {"state": RELOADED, "at": now}, f"reload  {label}{suffix}", 0


def _put_back(service: ServiceEntry, installed_path: Path, installed_bytes: bytes, *, load_it: bool,
              new_may_be_loaded: bool, launchctl: str, waits: launchd.Waits) -> tuple[str, bool]:
    """Make the old plist the file and what launchd holds; return what to add to the failure message and whether it is."""
    label = service.label
    try:
        _replace(installed_path, installed_bytes)
        if load_it:
            if new_may_be_loaded:
                launchd.bootout(launchctl, label, wait_s=waits.stop_s, look_s=waits.look_s)
            if not launchd.is_loaded(launchctl, label):
                launchd.bootstrap(launchctl, installed_path)
    except (launchd.LaunchdError, OSError) as error:
        return f" (and the old plist could not be put back: {error})", False
    if load_it and service.keep_alive:
        try:
            launchd.wait_until_running(launchctl, label, waits)
        except launchd.LaunchdError as error:
            return f" (the old plist is back, but the service does not run with it: {error})", True
    return " (the old plist is back)", True


def _watch_start(service: ServiceEntry, launchctl: str, waits: launchd.Waits) -> None:
    """Return once a service just loaded is as it should be: one that keeps running runs, another is listed."""
    if service.keep_alive:
        launchd.wait_until_running(launchctl, service.label, waits)
    elif not launchd.is_loaded(launchctl, service.label):
        raise launchd.LaunchdError("not loaded after bootstrap")


def _is_given_up(earlier: dict, digest: str) -> bool:
    """Whether this very plist has failed as often as it is tried."""
    return (earlier.get("state") == FAILED and earlier.get("desired_sha") == digest
            and earlier.get("attempts", 0) >= RELOAD_ATTEMPTS_ALLOWED)


def _failed_entry(action: str, message: str, digest: str, earlier: dict, now: str) -> dict:
    """The record of a failed attempt, counted and dated from the first failure of the same plist."""
    same = earlier.get("state") == FAILED and earlier.get("desired_sha") == digest
    return {"state": FAILED, "action": action, "error": message, "desired_sha": digest,
            "attempts": earlier.get("attempts", 0) + 1 if same else 1,
            "since": earlier["since"] if same else now}


def _replace(path: Path, content: bytes) -> None:
    """Write a file so that no reader sees half of it."""
    fresh = path.with_name(path.name + ".new")
    fresh.write_bytes(content)
    fresh.replace(path)


def _parse(content: bytes) -> dict | None:
    """The plist's contents, or None when the file is not a readable plist."""
    try:
        return plistlib.loads(content)
    except (plistlib.InvalidFileException, ExpatError, ValueError):
        return None
