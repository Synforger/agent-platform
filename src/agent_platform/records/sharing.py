"""Make two accounts' conversation records one folder, and take that back.

Called by `platform records share|unshare` and by `platform check`. A person runs it from a terminal outside
every session: a running Claude Code appends to its record by path, so both directions refuse while one runs.
The first of `claude_config_dirs` in the machine's cutover.toml holds the records and the second one's
`projects` becomes a link to it.

Each direction works from what is on the disk plus the record, so a run that stopped is finished by running it
again, or undone by running the other direction. Nothing is removed except a file whose identical twin stays
and a folder that is empty; both folders are cloned before the first change.
"""
import fcntl
import os
import shutil
import signal
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator

from agent_platform._common import launchd
from agent_platform.core import processes
from agent_platform.core.manifest import Manifest
from agent_platform.core.platform import Platform
from agent_platform.cutover import cutover
from agent_platform.records._internal import folder_pair, sharing_record
from agent_platform.update.update import LOCK_FILE

# The client wakes tabs, which starts Claude Code, so it is stopped for as long as the folders change.
CLIENT_TOOL = "claude-pwa-client"
CLAUDE_PROGRAM = "claude"
PROJECTS = "projects"
BACKUP_PREFIX = ".claude-backup-"
BACKUP_MODE = 0o700
COPYING_SUFFIX = ".platform-tmp"
# macOS's own cp: the only one that clones with -c, whatever comes first on PATH.
COPY_PROGRAM = "/bin/cp"
# What a closed terminal, Ctrl-C and a plain kill send.
STOP_SIGNALS = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)


class SharingError(RuntimeError):
    """The folders were not changed, or the change stopped; the message says which and why."""


@dataclass
class Preview:
    """What one direction would do now, and what keeps it from starting."""

    lines: list[str] = field(default_factory=list)
    refusals: list[str] = field(default_factory=list)


def running_claude() -> list[int]:
    """The Claude Code processes of this machine, the one this command was started from included."""
    return processes.pids_named(CLAUDE_PROGRAM)


def preview_share(platform: Platform, *, find_claude: Callable[[], list[int]] = running_claude) -> Preview:
    """What `share` would do; it changes nothing."""
    preview = Preview(refusals=_running(find_claude()))
    try:
        holder, linked, record = _share_folders(platform)
    except SharingError as error:
        preview.refusals.append(str(error))
        return preview
    preview.lines.append(f"holder {holder}: {folder_pair.count_files(holder)} files")
    if linked.is_symlink():
        preview.lines.append(f"linked {linked}: already leads to the holder (stage {record.stage})")
    elif linked.is_dir():
        found = folder_pair.survey(linked, holder)
        preview.lines.append(f"linked {linked}: {folder_pair.count_files(linked)} files; "
                             f"{len(found.moves)} entries to move, {len(found.same)} the same on both sides")
        preview.refusals += found.conflicts
    return preview


def preview_unshare(platform: Platform, *, find_claude: Callable[[], list[int]] = running_claude) -> Preview:
    """What `unshare` would do; it changes nothing."""
    preview = Preview(refusals=_running(find_claude()))
    try:
        holder, linked, record = _unshare_folders(platform)
    except SharingError as error:
        preview.refusals.append(str(error))
        return preview
    preview.lines.append(f"holder {holder}: {folder_pair.count_files(holder)} files")
    preview.lines.append(f"to give back to {linked}: {len(record.moves)} entries, {len(record.same)} copies; "
                         f"records written after the sharing outside those entries stay in the holder")
    preview.refusals += _taken_places(holder, linked, record)
    return preview


def share(manifest: Manifest, platform: Platform, *, launchctl: str = "launchctl",
          find_claude: Callable[[], list[int]] = running_claude, waits: launchd.Waits = launchd.Waits()) -> list[str]:
    """Move the linked account's records into the holder and leave a link; return a line per thing done."""
    with _update_lock(platform):
        _refuse(preview_share(platform, find_claude=find_claude).refusals)
        holder, linked, record = _share_folders(platform)
        if record.stage == sharing_record.SHARED and linked.is_symlink():
            # A run killed after its last change left the client stopped.
            _start_client(_client_plists(manifest, platform), launchctl, waits)
            return [f"already shared: {linked} -> {holder}"]
        with _client_stopped(manifest, platform, launchctl, waits):
            _refuse(_running(find_claude()))
            return _share_now(platform, holder, linked, record)


def unshare(manifest: Manifest, platform: Platform, *, launchctl: str = "launchctl",
            find_claude: Callable[[], list[int]] = running_claude, waits: launchd.Waits = launchd.Waits()) -> list[str]:
    """Take the link away and give the linked account its records back; return a line per thing done."""
    with _update_lock(platform):
        record = sharing_record.load_record(platform.root)
        if record.stage == sharing_record.SEPARATE and record.backups:
            # A run killed after its last change left the client stopped.
            _start_client(_client_plists(manifest, platform), launchctl, waits)
            return ["already separate: the records were given back"]
        _refuse(preview_unshare(platform, find_claude=find_claude).refusals)
        holder, linked, record = _unshare_folders(platform)
        with _client_stopped(manifest, platform, launchctl, waits):
            _refuse(_running(find_claude()))
            return _unshare_now(platform, holder, linked, record)


def problems(platform: Platform) -> list[str]:
    """What is wrong with a sharing this machine made (nothing on a machine that made none)."""
    record = sharing_record.load_record(platform.root)
    if record.stage == sharing_record.SEPARATE:
        return []
    if record.stage != sharing_record.SHARED:
        return [f"shared records unfinished: {record.linked} (stopped while {record.stage}; "
                f"platform records share finishes it, platform records unshare takes it back)"]
    if _leads_to(Path(record.linked), Path(record.holder)):
        return []
    return [f"shared records broken: {record.linked} does not lead to {record.holder} "
            f"(the client falls back to copying on an account move; end every session, then platform records share)"]


def _share_folders(platform: Platform) -> tuple[Path, Path, sharing_record.SharingRecord]:
    """The two folders and the record, once they are in a shape `share` can work from."""
    names = cutover.person_plan(platform).get("claude_config_dirs", [])
    if len(names) != 2:
        raise SharingError(f"needs two claude_config_dirs in {cutover.PLAN_FILE}, found {len(names)}")
    holder, linked = (platform.in_home(name) / PROJECTS for name in names)
    record = sharing_record.load_record(platform.root)
    if record.stage != sharing_record.SEPARATE and (record.holder, record.linked) != (str(holder), str(linked)):
        raise SharingError(f"the record names other folders: {record.linked} -> {record.holder}")
    if not folder_pair.is_real_dir(holder):
        raise SharingError(f"not a folder: {holder}")
    if linked.is_symlink():
        if not _leads_to(linked, holder):
            raise SharingError(f"a link to somewhere else: {linked} -> {os.readlink(linked)}")
        if record.stage == sharing_record.SEPARATE:
            raise SharingError(f"linked by hand, with no record to take it back from: {linked}")
    elif linked.is_dir():
        _refuse_one_folder(holder, linked)
        if linked.lstat().st_dev != holder.lstat().st_dev:
            raise SharingError(f"on another disk: {linked}")
    elif folder_pair.is_there(linked):
        raise SharingError(f"not a folder: {linked}")
    elif record.stage == sharing_record.SEPARATE:
        raise SharingError(f"no such folder: {linked}")
    return holder, linked, record


def _unshare_folders(platform: Platform) -> tuple[Path, Path, sharing_record.SharingRecord]:
    """The two folders and the record, once they are in a shape `unshare` can work from."""
    record = sharing_record.load_record(platform.root)
    if record.stage == sharing_record.SEPARATE:
        raise SharingError("this machine's records are not shared")
    holder, linked = Path(record.holder), Path(record.linked)
    if not folder_pair.is_real_dir(holder):
        raise SharingError(f"not a folder: {holder}")
    if linked.is_symlink() and not _leads_to(linked, holder):
        raise SharingError(f"a link to somewhere else: {linked} -> {os.readlink(linked)}")
    if folder_pair.is_there(linked) and not linked.is_symlink() and not linked.is_dir():
        raise SharingError(f"not a folder: {linked}")
    if folder_pair.is_real_dir(linked):
        _refuse_one_folder(holder, linked)
    return holder, linked, record


def _refuse_one_folder(holder: Path, linked: Path) -> None:
    """Stop when the two paths lead to one folder or into each other: each file would pass as its own twin."""
    for inner, outer in ((holder.resolve(), linked), (linked.resolve(), holder)):
        if any(folder.samefile(outer) for folder in (inner, *inner.parents)):
            raise SharingError(f"one folder, not two: {linked} and {holder}")


def _share_now(platform: Platform, holder: Path, linked: Path, record: sharing_record.SharingRecord) -> list[str]:
    """The sharing itself, with every writer stopped."""
    found = folder_pair.Survey()
    has_folder = folder_pair.is_real_dir(linked)
    if has_folder:
        _remove_half_copies(linked, record)
        found = folder_pair.survey(linked, holder)
        _refuse(found.conflicts)
    expected = folder_pair.count_files(holder) + folder_pair.count_files(linked) - len(found.same)
    lines = []
    if has_folder:
        copies = _backup(platform, {"": holder, f"-{linked.parent.name.lstrip('.')}": linked})
        lines += [f"backup  {copy}" for copy in copies]
        if record.stage == sharing_record.SEPARATE:
            record = sharing_record.SharingRecord(mode=linked.stat().st_mode & 0o777, backups=record.backups)
        record.backups += map(str, copies)
    record.stage, record.holder, record.linked = sharing_record.SHARING, str(holder), str(linked)
    record.add(found.moves, found.same, found.dirs)
    sharing_record.save_record(platform.root, record)
    for relative in found.moves:
        (linked / relative).rename(holder / relative)
    for relative in found.same:
        (linked / relative).unlink()
    for relative in sorted(found.dirs, reverse=True):
        (linked / relative).rmdir()
    if has_folder:
        linked.rmdir()
    if not linked.is_symlink():
        linked.symlink_to(holder)
    counted = folder_pair.count_files(linked.resolve())
    if counted != expected:
        raise SharingError(f"{counted} files after the move, expected {expected}; the copies are in the backups")
    record.stage = sharing_record.SHARED
    sharing_record.save_record(platform.root, record)
    lines.append(f"shared  {linked} -> {holder}: {counted} files, as counted before")
    lines.append("the backups stay until a person removes them: " + " ".join(record.backups))
    return lines


def _unshare_now(platform: Platform, holder: Path, linked: Path, record: sharing_record.SharingRecord) -> list[str]:
    """The taking back itself, with every writer stopped."""
    _refuse(_taken_places(holder, linked, record))
    _remove_half_copies(linked, record)
    expected = folder_pair.count_files(holder) + folder_pair.count_files(linked)
    sources = {"": holder}
    if folder_pair.is_real_dir(linked):
        sources[f"-{linked.parent.name.lstrip('.')}"] = linked
    copies = _backup(platform, sources)
    lines = [f"backup  {copy}" for copy in copies]
    record.backups += map(str, copies)
    record.stage = sharing_record.UNSHARING
    sharing_record.save_record(platform.root, record)
    if linked.is_symlink():
        linked.unlink()
    linked.mkdir(exist_ok=True)
    linked.chmod(record.mode)
    # An entry before the entries inside it, and all of them before the folders both sides had.
    for relative in record.moves:
        if folder_pair.is_there(holder / relative):
            (linked / relative).parent.mkdir(parents=True, exist_ok=True)
            (holder / relative).rename(linked / relative)
    for relative in record.dirs:
        (linked / relative).mkdir(parents=True, exist_ok=True)
        if folder_pair.is_real_dir(holder / relative):
            shutil.copystat(holder / relative, linked / relative)
    for relative in record.same:
        source, target = holder / relative, linked / relative
        if folder_pair.is_there(source) and not folder_pair.is_there(target):
            target.parent.mkdir(parents=True, exist_ok=True)
            half_copied = linked / f"{relative}{COPYING_SUFFIX}"
            shutil.copy2(source, half_copied, follow_symlinks=False)
            half_copied.rename(target)
            expected += 1
    kept, given_back = folder_pair.count_files(holder), folder_pair.count_files(linked)
    if kept + given_back != expected:
        raise SharingError(f"{kept + given_back} files after the move, expected {expected}; "
                           f"the copies are in the backups")
    sharing_record.save_record(platform.root, sharing_record.SharingRecord(backups=record.backups))
    lines.append(f"separate  {linked}: {given_back} files; {holder}: {kept} files")
    lines.append("the backups stay until a person removes them: " + " ".join(record.backups))
    return lines


def _taken_places(holder: Path, linked: Path, record: sharing_record.SharingRecord) -> list[str]:
    """Entries to give back whose place in the linked folder is taken (they would be written over)."""
    if linked.is_symlink():
        return []
    return [f"on both sides, not giving back over it: {relative}" for relative in record.moves
            if folder_pair.is_there(holder / relative) and folder_pair.is_there(linked / relative)]


def _remove_half_copies(linked: Path, record: sharing_record.SharingRecord) -> None:
    """Drop what a taking back left half copied when it stopped; the whole file is still in the holder."""
    if linked.is_symlink():
        return
    for relative in record.same:
        half_copied = linked / f"{relative}{COPYING_SUFFIX}"
        if folder_pair.is_there(half_copied):
            half_copied.unlink()


def _backup(platform: Platform, sources: dict[str, Path]) -> list[Path]:
    """Clone each folder to <home>/.claude-backup-<time><suffix>/projects, the shape the guard keeps as records."""
    stamp = base = datetime.now().strftime("%Y%m%d-%H%M")
    number = 1
    while any(folder_pair.is_there(platform.home / f"{BACKUP_PREFIX}{stamp}{suffix}") for suffix in sources):
        number += 1
        stamp = f"{base}-{number}"
    copies = []
    for suffix, source in sources.items():
        folder = platform.home / f"{BACKUP_PREFIX}{stamp}{suffix}"
        folder.mkdir(mode=BACKUP_MODE)
        target = folder / PROJECTS
        done = subprocess.run([COPY_PROGRAM, "-c", "-R", "-P", "-p", str(source), str(target)], capture_output=True, text=True)
        if done.returncode != 0:
            raise SharingError(f"backup of {source} failed, nothing moved: {done.stderr.strip()[-300:]}")
        if folder_pair.count_files(target) != folder_pair.count_files(source):
            raise SharingError(f"backup of {source} holds another number of files, nothing moved: {target}")
        copies.append(folder)
    return copies


@contextmanager
def _update_lock(platform: Platform) -> Iterator[None]:
    """Hold the update's lock, so no update restarts the client in the middle."""
    path = platform.root / LOCK_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise SharingError("platform update is running: run this again when it has finished") from error
        yield


@contextmanager
def _client_stopped(manifest: Manifest, platform: Platform, launchctl: str, waits: launchd.Waits) -> Iterator[None]:
    """Stop the client's resident services, and start the installed ones again however the work ends."""
    installed = _client_plists(manifest, platform)
    # Cut short, this would leave the client stopped, and the operator's way in to the tabs with it. The programs
    # started meanwhile inherit the ignoring.
    earlier = {number: signal.signal(number, signal.SIG_IGN) for number in STOP_SIGNALS}
    try:
        try:
            for label in installed:
                launchd.bootout(launchctl, label, wait_s=waits.stop_s, look_s=waits.look_s)
            yield
        finally:
            _start_client(installed, launchctl, waits)
    finally:
        for number, handler in earlier.items():
            signal.signal(number, handler)


def _client_plists(manifest: Manifest, platform: Platform) -> dict[str, Path]:
    """The installed plist of each resident service of the client, by label."""
    installed = {}
    for service in manifest.services:
        plist = platform.in_home(f"Library/LaunchAgents/{service.label}.plist")
        if service.tool == CLIENT_TOOL and service.keep_alive and plist.is_file():
            installed[service.label] = plist
    return installed


def _start_client(installed: dict[str, Path], launchctl: str, waits: launchd.Waits) -> None:
    """Start the client's services that are not loaded, and return once each one runs."""
    failed = []
    for label, plist in installed.items():
        try:
            if not launchd.is_loaded(launchctl, label):
                launchd.bootstrap(launchctl, plist)
            launchd.wait_until_running(launchctl, label, waits)
        except launchd.LaunchdError as error:
            failed.append(f"{label} did not start ({error}): launchctl bootstrap {launchd.domain()} {plist}")
    if failed:
        raise SharingError("; ".join(failed))


def _running(pids: list[int]) -> list[str]:
    """The refusal for Claude Code processes that still run."""
    return [f"claude is running (pid {' '.join(map(str, pids))}): end every session first"] if pids else []


def _refuse(reasons: list[str]) -> None:
    """Stop before any change when there is a reason to."""
    if reasons:
        raise SharingError("not starting: " + "\n".join(reasons))


def _leads_to(linked: Path, holder: Path) -> bool:
    """Whether `linked` is a link that ends in the holder's folder."""
    try:
        return linked.is_symlink() and linked.samefile(holder)
    except OSError:
        return False
