"""Switch a machine over to a built platform, and switch it back.

Called by `platform cutover` and `platform rollback`. The steps come from the person's
<root>/config/platform/cutover.toml (what to move, copy and rewrite on that machine) and from what
`platform build` staged (plists, commands, links). Every step that changes something records how to undo
it in <root>/state/platform/cutover.json before the next step starts, so a stopped cutover resumes where it
stopped and a rollback undoes exactly what was done, newest first. A rollback then takes out the services
`platform update` or `platform reload` installed, which no step records.
"""
import copy
import json
import os
import plistlib
import shutil
import subprocess
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from xml.parsers.expat import ExpatError

from agent_platform._common import launchd
from agent_platform.core import claude_code, processes
from agent_platform.core.manifest import Manifest
from agent_platform.core.platform import Platform
from agent_platform.update import lock as update_lock, record as update_record

PLAN_FILE = "config/platform/cutover.toml"
RECORD_FILE = "state/platform/cutover.json"
BACKUP_DIR = "state/platform/rollback"
# launchctl bootout returns before a service with open terminals has left launchd; the home client took
# about 3 s, and a bootstrap of the same label in that time fails. Wait ten times that before giving up.
STOP_WAIT_S = 30.0
STOP_LOOK_INTERVAL_S = 0.1


class CutoverError(RuntimeError):
    """A step could not run; the message names the step."""


@dataclass(frozen=True)
class Step:
    """One step of a cutover, with what it acts on."""

    id: str
    kind: str
    detail: dict


def plan(manifest: Manifest, platform: Platform) -> list[Step]:
    """Every step of this machine's cutover, in order."""
    person = person_plan(platform)
    labels = [service.label for service in manifest.services]
    steps = [Step(f"stop:{label}", "stop", {"label": label}) for label in labels]
    # Copies first: a copy may read from inside a checkout that a move then takes away.
    for entry in person.get("copy", []):
        steps.append(Step(f"copy:{entry['from']}", "copy", entry))
    for move in person.get("move", []):
        steps.append(Step(f"move:{move['from']}", "move", move))
    for move in person.get("move", []):
        for config_dir in person.get("claude_config_dirs", []):
            steps.append(Step(f"claude-projects:{config_dir}:{move['from']}", "claude_projects",
                              {"config_dir": config_dir, "from": move["from"], "to": move["to"]}))
            steps.append(Step(f"claude-trust:{config_dir}:{move['from']}", "claude_trust",
                              {"config_dir": config_dir, "from": move["from"], "to": move["to"]}))
    for rewrite in person.get("rewrite", []):
        steps.append(Step(f"rewrite:{rewrite['file']}", "rewrite", rewrite))
    for append in person.get("append", []):
        steps.append(Step(f"append:{append['file']}", "append", append))
    staged = platform.staged_dir()
    links_file = staged / "links.json"
    for link in json.loads(links_file.read_text(encoding="utf-8")) if links_file.is_file() else []:
        steps.append(Step(f"link:{link['at']}", "link", link))
    for command in manifest.commands:
        steps.append(Step(f"command:{command.name}", "install", {
            "from": str(staged / "bin" / command.name), "to": str(platform.in_home(f".local/bin/{command.name}"))}))
    for label in labels:
        steps.append(Step(f"plist:{label}", "install", {
            "from": str(staged / "launchd" / f"{label}.plist"),
            "to": str(platform.in_home(f"Library/LaunchAgents/{label}.plist"))}))
    for run in person.get("run", []):
        steps.append(Step(f"run:{run['name']}", "run", run))
    steps += [Step(f"start:{service.label}", "start", {"label": service.label}) for service in manifest.services
              if not service.stopped]
    return steps


def blockers(manifest: Manifest, platform: Platform, *, process_names: tuple[str, ...] = ("claude",),
             allowed_pids: frozenset[int] = frozenset()) -> list[str]:
    """Reasons not to start a cutover now (an empty list means it may start).

    A running Claude Code keeps appending to its transcript by path, so it would write into the folder the
    cutover renames; every session ends before the switch. `allowed_pids` names the sessions that drive the
    cutover themselves and handle their own transcript afterwards.
    """
    problems = []
    for name in process_names:
        running = [str(pid) for pid in processes.pids_named(name) if pid not in allowed_pids]
        if running:
            problems.append(f"{name} is running (pid {' '.join(running)}): end every session first")
    if not (platform.staged_dir() / "links.json").is_file():
        problems.append("nothing is staged: run `platform build` first")
    problems += missing_sources(manifest, platform)
    return problems


def missing_sources(manifest: Manifest, platform: Platform) -> list[str]:
    """What a step not yet done reads from the home and does not find there (an empty list means none).

    Such a step stops the cutover only when it is reached, after the services were stopped; found before
    the start, nothing is stopped. Steps already done are skipped, so a cutover that stopped can resume.
    """
    done = {entry["id"] for entry in _load_record(platform)}
    missing = []
    for step in plan(manifest, platform):
        if step.id in done:
            continue
        if step.kind in {"copy", "move"}:
            source = platform.in_home(step.detail["from"])
        elif step.kind == "rewrite" and step.detail["file"].startswith("~/"):
            source = platform.in_home(step.detail["file"])
        else:
            continue
        if not source.exists():
            missing.append(f"{step.id}: {source} does not exist")
    return missing


def person_plan(platform: Platform) -> dict:
    """This machine's cutover.toml (empty when the machine has none)."""
    return _read_toml(platform.root / PLAN_FILE)


def done_steps(platform: Platform) -> set[str]:
    """The ids of the steps a cutover has done and not rolled back."""
    return {entry["id"] for entry in _load_record(platform)}


def cutover(manifest: Manifest, platform: Platform, *, launchctl: str = "launchctl") -> list[str]:
    """Run the steps not yet done; return one line per step with its time."""
    record = _load_record(platform)
    done = {entry["id"] for entry in record}
    lines = []
    started = time.monotonic()
    for step in plan(manifest, platform):
        if step.id in done:
            lines.append(f"done    {step.id}")
            continue
        begun = time.monotonic()
        undo = _apply(step, platform, launchctl)
        record.append({"id": step.id, "kind": step.kind, "undo": undo})
        _save_record(platform, record)
        lines.append(f"{time.monotonic() - begun:6.2f}s {step.id}")
    lines.append(f"total {time.monotonic() - started:.2f}s")
    return lines


def rollback(manifest: Manifest, platform: Platform, *, launchctl: str = "launchctl") -> list[str]:
    """Undo every recorded step, newest first, then take out the services installed outside the steps; return one line
    per thing undone.

    The services are taken out holding the update's lock. While an update runs none is, and a line starting `failed`
    says so; running the rollback again takes them out.
    """
    record = _load_record(platform)
    lines = []
    while record:
        entry = record[-1]
        _undo(entry, platform, launchctl)
        record.pop()
        _save_record(platform, record)
        lines.append(f"undone  {entry['id']}")
    try:
        with update_lock.hold(platform):
            return lines + _remove_installed_services(manifest, platform, launchctl)
    except update_lock.UpdateRunningError:
        return lines + ["failed  another update is running; run rollback again in a minute"]


def _remove_installed_services(manifest: Manifest, platform: Platform, launchctl: str) -> list[str]:
    """Take out the declared and recorded services still installed once every step is undone; one line for each.

    What the steps replaced is back by then, so a plist made for this platform root did not come from before it: it
    was installed by `update`, `reload` or a hand. A plist from before the platform is left as it is. A service
    recorded as installed whose plist is gone is taken out of launchd too.
    """
    record = update_record.load(platform)
    services = record["services"]
    lines = []
    for label in dict.fromkeys([*(service.label for service in manifest.services), *services]):
        plist_path = platform.in_home(f"Library/LaunchAgents/{label}.plist")
        is_left_loaded = (services.get(label, {}).get("state") == update_record.INSTALLED
                          and not plist_path.is_file())
        if not (is_left_loaded or _is_made_for(plist_path, platform)):
            continue
        _stop_service(launchctl, label)
        plist_path.unlink(missing_ok=True)
        if services.pop(label, None) is not None:
            update_record.save(platform, record)
        lines.append(f"undone  install:{label}")
    return lines


def _is_made_for(plist_path: Path, platform: Platform) -> bool:
    """Whether the plist is one made for this platform: it hands the job this root as AGENT_PLATFORM_ROOT."""
    try:
        body = plistlib.loads(plist_path.read_bytes())
        return body["EnvironmentVariables"]["AGENT_PLATFORM_ROOT"] == str(platform.root)
    except (OSError, plistlib.InvalidFileException, ExpatError, ValueError, KeyError, TypeError):
        return False


def _apply(step: Step, platform: Platform, launchctl: str) -> dict:
    """Run one step and return what undoing it needs."""
    detail = step.detail
    if step.kind == "stop":
        _stop_service(launchctl, detail["label"])
        return {"label": detail["label"]}
    if step.kind == "start":
        _start_service(launchctl, detail["label"], platform)
        return {"label": detail["label"]}
    if step.kind == "move":
        source, target = platform.in_home(detail["from"]), platform.root / detail["to"]
        if target.exists():
            raise CutoverError(f"{step.id}: {target} already exists")
        made = _make_parents(target.parent)
        source.rename(target)
        if detail.get("link_back"):
            source.symlink_to(target)
        return {"from": str(source), "to": str(target), "link_back": bool(detail.get("link_back")), "made": made}
    if step.kind == "copy":
        source, target = platform.in_home(detail["from"]), platform.root / detail["to"]
        if not source.exists():
            raise CutoverError(f"{step.id}: {source} does not exist")
        if target.is_dir() and not target.is_symlink() and not any(target.iterdir()):
            target.rmdir()  # an empty folder the build made for a service's logs is not in the way
        if target.exists():
            raise CutoverError(f"{step.id}: {target} already exists")
        made = _make_parents(target.parent)
        _copy(source, target)
        return {"to": str(target), "made": made}
    if step.kind == "claude_projects":
        return {"renamed": _rename_claude_projects(platform, detail)}
    if step.kind == "claude_trust":
        return _carry_claude_state(platform, detail)
    if step.kind == "rewrite":
        path = _resolve(platform, detail["file"])
        backup = _backup(platform, step.id, path)
        text = path.read_text(encoding="utf-8")
        for old, new in detail["replace"]:
            text = text.replace(_fill(platform, old), _fill(platform, new))
        path.write_text(text, encoding="utf-8")
        return {"file": str(path), "backup": backup}
    if step.kind == "append":
        path = _resolve(platform, detail["file"])
        backup = _backup(platform, step.id, path) if path.exists() else None
        made = _make_parents(path.parent)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(_fill(platform, detail["text"]).rstrip("\n") + "\n")
        return {"file": str(path), "backup": backup, "made": made}
    if step.kind in {"link", "install"}:
        target = Path(detail["at"] if step.kind == "link" else detail["to"])
        backup = _backup(platform, step.id, target) if target.exists() or target.is_symlink() else None
        made = _make_parents(target.parent)
        if target.exists() or target.is_symlink():
            target.unlink() if not target.is_dir() or target.is_symlink() else shutil.rmtree(target)
        if step.kind == "link":
            target.symlink_to(detail["to"])
        else:
            shutil.copy2(detail["from"], target)
        return {"file": str(target), "backup": backup, "made": made}
    if step.kind == "run":
        done = subprocess.run(_fill(platform, detail["command"]), shell=True, capture_output=True, text=True)
        if done.returncode != 0:
            raise CutoverError(f"{step.id}: exited {done.returncode}: {done.stderr.strip()[-400:]}")
        return {"undo": detail.get("undo")}
    raise CutoverError(f"{step.id}: unknown step kind {step.kind}")


def _undo(entry: dict, platform: Platform, launchctl: str) -> None:
    """Undo one recorded step."""
    kind, undo = entry["kind"], entry["undo"]
    if kind == "stop":
        _start_service(launchctl, undo["label"], platform, missing_ok=True)
    elif kind == "start":
        _stop_service(launchctl, undo["label"])
    elif kind == "move":
        source, target = Path(undo["from"]), Path(undo["to"])
        if undo["link_back"] and source.is_symlink():
            source.unlink()
        target.rename(source)
    elif kind == "copy":
        target = Path(undo["to"])
        shutil.rmtree(target) if target.is_dir() else target.unlink(missing_ok=True)
    elif kind == "claude_projects":
        for old, new in reversed(undo["renamed"]):
            Path(new).rename(old)
    elif kind == "claude_trust" and undo["file"]:
        _drop_claude_state(Path(undo["file"]), undo)
    elif kind in {"rewrite", "append", "link", "install"}:
        target = Path(undo["file"])
        if target.is_symlink() or target.is_file():
            target.unlink()
        elif target.is_dir():
            shutil.rmtree(target)
        if undo["backup"]:
            backup = Path(undo["backup"])
            backup.rename(target)
    elif kind == "run" and undo.get("undo"):
        subprocess.run(_fill(platform, undo["undo"]), shell=True, check=False)
    for folder in reversed(undo.get("made", [])):
        if Path(folder).is_dir() and not any(Path(folder).iterdir()):
            Path(folder).rmdir()


def _rename_claude_projects(platform: Platform, detail: dict) -> list[tuple[str, str]]:
    """Rename Claude Code's transcript folders of a moved checkout to the key of its new path.

    Claude Code names a project's folder after the real path it was started in, with every character other
    than a letter or a digit turned into `-`; the folders of sub-folders share the moved path's key as prefix.
    """
    projects = platform.in_home(detail["config_dir"]) / "projects"
    old_key = claude_key(platform.in_home(detail["from"]))
    new_key = claude_key(platform.root / detail["to"])
    renamed = []
    if not projects.is_dir():
        return renamed
    for folder in sorted(projects.iterdir()):
        name = folder.name
        if name == old_key or name.startswith(old_key + "-"):
            target = projects / (new_key + name[len(old_key):])
            if target.exists():
                raise CutoverError(f"claude-projects: {target} already exists")
            folder.rename(target)
            renamed.append((str(folder), str(target)))
    return renamed


def _carry_claude_state(platform: Platform, detail: dict) -> dict:
    """Give a moved checkout, and every folder under it, the state Claude Code kept for its old path.

    Entries the new paths already have are kept as they are, except that the moved checkout becomes
    trusted when its old path was. The old entries stay, so a rollback finds them; the undo removes only
    what this step added, since Claude Code may have written to the file in between.
    """
    path = claude_code.state_file(platform, detail["config_dir"])
    if path is None:
        return {"file": None, "added": [], "trusted": {}}
    state = claude_code.load_state(path)
    projects = state.setdefault("projects", {})
    old, new = str(platform.in_home(detail["from"])), str(platform.root / detail["to"])
    added = []
    for key in sorted(projects):
        if key == old or key.startswith(old + "/"):
            moved = new + key[len(old):]
            if moved not in projects:
                projects[moved] = copy.deepcopy(projects[key])
                added.append(moved)
    trusted = {}
    if claude_code.is_trusted(state, Path(old)) and not claude_code.is_trusted(state, Path(new)):
        if new not in projects:
            projects[new] = {}
            added.append(new)
        else:
            trusted[new] = projects[new].get(claude_code.TRUST_KEY)
        projects[new][claude_code.TRUST_KEY] = True
    if added or trusted:
        claude_code.save_state(path, state)
    return {"file": str(path), "added": added, "trusted": trusted}


def _drop_claude_state(path: Path, undo: dict) -> None:
    """Take out of a Claude Code state file what `_carry_claude_state` put in."""
    if not path.is_file() or not (undo["added"] or undo["trusted"]):
        return
    state = claude_code.load_state(path)
    projects = state.get("projects", {})
    for key, before in undo["trusted"].items():
        if key in projects:
            if before is None:
                projects[key].pop(claude_code.TRUST_KEY, None)
            else:
                projects[key][claude_code.TRUST_KEY] = before
    for key in undo["added"]:
        projects.pop(key, None)
    claude_code.save_state(path, state)


def claude_key(path: Path) -> str:
    """The folder name Claude Code gives a project started in `path`."""
    return "".join(character if character.isascii() and character.isalnum() else "-" for character in str(path))


def _start_service(launchctl: str, label: str, platform: Platform, *, missing_ok: bool = False) -> None:
    """Load a service's plist from ~/Library/LaunchAgents into the user's launchd domain.

    With `missing_ok`, a plist that is not there is skipped; a bootstrap that fails always stops the step.
    """
    plist_path = platform.in_home(f"Library/LaunchAgents/{label}.plist")
    if not plist_path.is_file():
        if missing_ok:
            return
        raise CutoverError(f"bootstrap {label}: {plist_path} is missing")
    try:
        launchd.bootstrap(launchctl, plist_path)
    except launchd.LaunchdError as error:
        raise CutoverError(f"bootstrap {label}: {error}") from error


def _stop_service(launchctl: str, label: str) -> None:
    """Take a service out of the user's launchd domain and return once launchd no longer lists it."""
    try:
        launchd.bootout(launchctl, label, wait_s=STOP_WAIT_S, look_s=STOP_LOOK_INTERVAL_S)
    except launchd.LaunchdError as error:
        raise CutoverError(f"bootout {label}: {error}") from error


def _make_parents(folder: Path) -> list[str]:
    """Create `folder` and any missing parents; return the ones created, outermost first."""
    missing = []
    while not folder.exists():
        missing.append(folder)
        folder = folder.parent
    for path in reversed(missing):
        path.mkdir()
    return [str(path) for path in reversed(missing)]


def _copy(source: Path, target: Path) -> None:
    """Copy a file or folder; on macOS as an APFS clone, which shares the blocks and takes no time."""
    clone = subprocess.run(["cp", "-c", "-R", "-P", "-p", str(source), str(target)], capture_output=True)
    if clone.returncode == 0:
        return
    if target.exists():
        shutil.rmtree(target) if target.is_dir() else target.unlink()
    if source.is_dir():
        shutil.copytree(source, target, symlinks=True)
    else:
        shutil.copy2(source, target)


def _backup(platform: Platform, step_id: str, path: Path) -> str:
    """Move or copy what a step replaces into the rollback folder; return where it went."""
    safe = "".join(character if character.isalnum() else "_" for character in step_id)
    target = platform.root / BACKUP_DIR / safe
    target.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        target.symlink_to(os.readlink(path))
    elif path.is_dir():
        shutil.copytree(path, target, symlinks=True)
    else:
        shutil.copy2(path, target)
    return str(target)


def _resolve(platform: Platform, file: str) -> Path:
    """A rewrite's file: `~/` is the home, anything else is under the platform root."""
    return platform.in_home(file) if file.startswith("~/") else platform.root / file


def _fill(platform: Platform, text: str) -> str:
    """Fill {root}, {home} and the Claude key placeholders {key:<path>} of a cutover value."""
    text = platform.expand(text)
    while "{key:" in text:
        start = text.index("{key:")
        end = text.index("}", start)
        text = text[:start] + claude_key(Path(text[start + 5:end])) + text[end + 1:]
    return text


def _read_toml(path: Path) -> dict:
    """A TOML file as a dict (an absent file reads as empty)."""
    if not path.is_file():
        return {}
    with path.open("rb") as handle:
        return tomllib.load(handle)


def _load_record(platform: Platform) -> list[dict]:
    """The steps done so far."""
    path = platform.root / RECORD_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []


def _save_record(platform: Platform, record: list[dict]) -> None:
    """Write the record atomically."""
    path = platform.root / RECORD_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
