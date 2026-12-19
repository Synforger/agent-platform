"""Put the links and commands the manifest declares into the home, once a switch-over has run.

Called by `platform update` at the end of every run, after the repositories were taken. The switch-over (cutover.py)
installs the entry points the manifest declared then; one declared later (a link, a command) has no step to put it in,
and the switch-over cannot run while a session does, so update puts it in. A place with nothing at it gets the
declared link or command; one that already holds it is left; one that holds anything else is never replaced, and is
said once and named by `platform check`. What update puts in is added to the switch-over's record as the step the
switch-over would have recorded, so `platform rollback` takes it out and a later `platform cutover` finds it done.
The staged links.json and staged/bin are written again first, by the functions `platform build` uses.
"""
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from agent_platform.build import build
from agent_platform.build._internal import render
from agent_platform.core.manifest import Manifest
from agent_platform.core.platform import Platform
from agent_platform.cutover import cutover
from agent_platform.update._internal import entry_point_plan
from agent_platform.update._internal.entry_point_plan import Found, Verdict
from agent_platform.update.service_reload import is_switched_over


@dataclass(frozen=True)
class _EntryPoint:
    """One declared link or command: its step in the switch-over's record, where it belongs, and how to put it in."""

    step_id: str
    kind: str
    at: Path
    verdict: Verdict
    shown: str
    put_in: Callable[[], None]


def place_entry_points(manifest: Manifest, platform: Platform, said: dict[str, str]) -> tuple[list[str], int]:
    """Put in every declared link and command that has nothing at its place; return the lines and the failures.

    `said` is the record's `entry_points` part (place -> why it was left) and is updated in place: a place is said once
    for the same reason, and forgotten when it holds what the declaration wants or is no longer declared. A machine
    that has not switched over is left as it is.
    """
    if not is_switched_over(cutover.done_steps(platform)):
        return [], 0
    try:
        build.stage_commands(manifest, platform)
        build.stage_links(manifest, platform)
    except (render.RenderError, OSError) as error:
        return [f"failed  entry points: not staged: {error}"], 1
    lines: list[str] = []
    failures = 0
    entries = [*_links(manifest, platform), *_commands(manifest, platform)]
    for entry in entries:
        done, failed = _reconcile(entry, platform, said)
        lines += done
        failures += failed
    declared = {str(entry.at) for entry in entries}
    for place in [place for place in said if place not in declared]:
        del said[place]
    return lines, failures


def _links(manifest: Manifest, platform: Platform) -> list[_EntryPoint]:
    """The declared links, each with what to do about it now."""
    entries = []
    for link in manifest.links:
        at, to = platform.in_home(link.at), str(platform.root / link.to)
        entries.append(_EntryPoint(f"link:{at}", "link", at, entry_point_plan.judge_link(_found(at), to),
                                   f"link {at} -> {to}", lambda at=at, to=to: at.symlink_to(to)))
    return entries


def _commands(manifest: Manifest, platform: Platform) -> list[_EntryPoint]:
    """The declared commands, each with what to do about it now (the script is the one staged just before)."""
    entries = []
    for command in manifest.commands:
        at, staged = platform.in_home(f".local/bin/{command.name}"), platform.staged_dir() / "bin" / command.name
        entries.append(_EntryPoint(f"command:{command.name}", "install", at,
                                   entry_point_plan.judge_command(_found(at), staged.read_bytes()),
                                   f"command {at}", lambda at=at, staged=staged: shutil.copy2(staged, at)))
    return entries


def _reconcile(entry: _EntryPoint, platform: Platform, said: dict[str, str]) -> tuple[list[str], int]:
    """Act on one verdict: put the entry point in and record the step, or say once why it is left."""
    place = str(entry.at)
    if entry.verdict.action == entry_point_plan.SAME:
        said.pop(place, None)
        return [], 0
    if entry.verdict.action == entry_point_plan.LEAVE:
        if said.get(place) == entry.verdict.reason:
            return [], 0
        said[place] = entry.verdict.reason
        return [f"skip    {place}: {entry.verdict.reason} (left as it is)"], 0
    try:
        made = _make_parents(entry.at.parent)
        entry.put_in()
        _record_step(platform, entry, made)
    except OSError as error:
        return [f"failed  {entry.shown}: {error}"], 1
    said.pop(place, None)
    return [f"place   {entry.shown}"], 0


def _found(at: Path) -> Found:
    """What lies at `at`, without following a link there; a place that cannot be read counts as another kind of thing,
    which is left as it is."""
    try:
        if at.is_symlink():
            return Found(entry_point_plan.LINK, target=os.readlink(at))
        if at.is_file():
            return Found(entry_point_plan.FILE, content=at.read_bytes())
        return Found(entry_point_plan.OTHER if at.exists() else entry_point_plan.NOTHING)
    except OSError:
        return Found(entry_point_plan.OTHER)


def _make_parents(folder: Path) -> list[str]:
    """Create `folder` and any missing parents; return the ones created, outermost first (what a rollback may take out)."""
    missing = []
    while not folder.exists():
        missing.append(folder)
        folder = folder.parent
    for path in reversed(missing):
        path.mkdir()
    return [str(path) for path in reversed(missing)]


def _record_step(platform: Platform, entry: _EntryPoint, made: list[str]) -> None:
    """Append the step to the switch-over's record in the form `cutover` writes for a link or a command, so that
    undoing it is the switch-over's own undo (the file is taken out, the folders made for it too when empty). A step the
    switch-over already recorded stays as it is: its undo also puts back what the switch-over replaced."""
    path = platform.root / cutover.RECORD_FILE
    steps = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
    if any(step["id"] == entry.step_id for step in steps):
        return
    steps.append({"id": entry.step_id, "kind": entry.kind, "undo": {"file": str(entry.at), "backup": None, "made": made}})
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(steps, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
