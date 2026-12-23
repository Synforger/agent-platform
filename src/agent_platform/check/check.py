"""Check a built platform against its manifest: list what is missing or wrong, and count each repository's drift from its template.

Called by `platform check`; it reads the platform and runs read-only git, Python, launchctl and tailscale probes.
"""
import json
import os
import subprocess
from datetime import datetime
from pathlib import Path

from agent_platform._common import launchd
from agent_platform.check._internal import load_line, tailscale_openings, tailscale_status, template_drift, update_lines
from agent_platform.core import claude_code
from agent_platform.core.manifest import Manifest
from agent_platform.core.platform import Platform
from agent_platform.cutover import cutover
from agent_platform.records import sharing
from agent_platform.update import record as update_record
from agent_platform.update import service_reload

# How long a repository's own check may take. `platform check` runs at every agent's startup, so a check that hangs
# would hold the startup screen; past this it is named as not finished.
TOOL_CHECK_TIMEOUT_S = 30
# How much of a failed check's error output is shown when it printed no lines of its own.
TOOL_CHECK_OUTPUT_TAIL = 300


def check_build(manifest: Manifest, platform: Platform, *, launchctl: str = "launchctl") -> list[str]:
    """Every problem found, one line each (an empty list means the build is whole)."""
    problems = []
    problems += _unknown_keys(manifest)
    problems += _folders(manifest, platform)
    problems += _repos(manifest, platform)
    problems += _envs(manifest, platform)
    problems += _staged(manifest, platform)
    problems += _templates(manifest, platform)
    problems += _trust(platform)
    problems += _services(manifest, platform, launchctl)
    problems += _tailscale(manifest)
    problems += _entry_points(manifest, platform)
    problems += _updates(manifest, platform)
    problems += _restart_on(manifest)
    problems += _hand_edits(manifest, platform)
    problems += _tool_checks(manifest, platform)
    problems += load_line.problems(manifest.load_line)
    problems += sharing.problems(platform)
    return problems


def update_notes(manifest: Manifest, platform: Platform) -> list[str]:
    """Lines about what `platform update` is holding back for now (a reload that waits while the tool is busy, a head
    whose Actions are not done, a repository this machine stands still), and why the openings no service answers are
    open.

    Like the drift lines these are to read, not problems: they do not change the exit status.
    """
    paths = {repo.name: repo.path for repo in manifest.repos}
    stopped = [f"service stopped on purpose: {service.label} ({service.stopped}; do not load it)"
               for service in manifest.services if service.stopped]
    # update records the freeze of an auto-updated repository; the others' are only in the declaration.
    frozen = [f"repo frozen: {repo.path} ({repo.freeze}; do not move it)"
              for repo in manifest.repos if repo.freeze and not repo.auto_update]
    held = update_lines.notes(update_record.load(platform), paths, datetime.now().astimezone())
    return stopped + frozen + tailscale_openings.notes(manifest.outside_openings) + held


def drift_lines(manifest: Manifest, platform: Platform) -> list[str]:
    """One line per repository made from a template: how many of the template's files it lacks, changes and keeps.

    These are counts to read, not problems: fixing a repository is that repository's own work.
    """
    lines = []
    for repo in manifest.repos:
        if not repo.template or not _is_checkout(platform.repo_dir(repo)):
            continue
        try:
            shipped = _shipped(manifest, platform, repo.template)
        except template_drift.TemplateError:
            continue
        count = template_drift.drift(platform.repo_dir(repo), shipped)
        lines.append(f"template drift: {repo.path} from {repo.template}: "
                     f"{count.missing} missing, {count.differ} differ, {count.same} same")
    return lines


def _unknown_keys(manifest: Manifest) -> list[str]:
    """A key the manifest files set that this code has no field for: a misspelt key, or a newer manifest than this code."""
    return [f"manifest key this code does not know: {key}" for key in manifest.unknown_keys]


def _folders(manifest: Manifest, platform: Platform) -> list[str]:
    """Top-level folders that are missing."""
    return [f"folder missing: {folder}/" for folder in manifest.folders if not (platform.root / folder).is_dir()]


def _repos(manifest: Manifest, platform: Platform) -> list[str]:
    """Repositories that are missing or on another branch (adopted ones are checked after cutover)."""
    problems = []
    for repo in manifest.repos:
        if repo.adopt or not repo.url:
            continue
        target = platform.repo_dir(repo)
        if not (target / ".git").exists():
            problems.append(f"repo missing: {repo.path}")
            continue
        if repo.freeze:
            # This machine leaves it where it is on purpose, which may be off its branch: update_notes says why.
            continue
        branch = _git(target, "rev-parse", "--abbrev-ref", "HEAD")
        if branch != repo.branch:
            problems.append(f"repo on {branch or 'no branch'}, want {repo.branch}: {repo.path}")
    return problems


def _envs(manifest: Manifest, platform: Platform) -> list[str]:
    """Environments whose Python does not start."""
    problems = []
    for repo in manifest.repos:
        if not repo.env or repo.adopt:
            continue
        python = platform.env_dir(manifest, repo.name) / "bin" / "python"
        done = subprocess.run([str(python), "-c", "pass"], capture_output=True) if python.exists() else None
        if done is None or done.returncode != 0:
            problems.append(f"env does not run: {manifest.envs}/{repo.name}/")
    return problems


def _staged(manifest: Manifest, platform: Platform) -> list[str]:
    """Staged entry points that are missing, and links whose target is not in the platform."""
    staged = platform.staged_dir()
    problems = [f"staged plist missing: {service.label}" for service in manifest.services
                if not (staged / "launchd" / f"{service.label}.plist").is_file()]
    problems += [f"staged command missing: {command.name}" for command in manifest.commands
                 if not (staged / "bin" / command.name).is_file()]
    if manifest.services and not platform.launcher_path().is_file():
        problems.append(f"launcher missing: {platform.launcher_path()} (platform build makes it)")
    links_file = staged / "links.json"
    if not links_file.is_file():
        return problems + ["staged links.json missing"]
    adopted = [platform.root / repo.path for repo in manifest.repos if repo.adopt]
    for link in json.loads(links_file.read_text(encoding="utf-8")):
        target = Path(link["to"])
        if not target.exists() and not any(target.is_relative_to(path) for path in adopted):
            problems.append(f"link target missing: {link['at']} -> {target}")
    return problems


def _templates(manifest: Manifest, platform: Platform) -> list[str]:
    """Repositories that name a template the manifest does not hold, or one whose sync list cannot be read."""
    problems = []
    for repo in manifest.repos:
        if not repo.template:
            continue
        try:
            _shipped(manifest, platform, repo.template)
        except template_drift.TemplateError as error:
            problems.append(f"template unusable for {repo.path}: {error}")
    return problems


def _trust(platform: Platform) -> list[str]:
    """Moved checkouts that a Claude Code config folder trusted at the old path and does not trust now.

    A session started in such a checkout stops at the question whether to trust the folder, so a tab that
    starts one unattended never comes up.
    """
    person = cutover.person_plan(platform)
    done = cutover.done_steps(platform)
    problems = []
    for move in person.get("move", []):
        if f"move:{move['from']}" not in done:
            continue
        old, new = platform.in_home(move["from"]), platform.root / move["to"]
        for config_dir in person.get("claude_config_dirs", []):
            path = claude_code.state_file(platform, config_dir)
            if path is None:
                continue
            state = claude_code.load_state(path)
            if claude_code.is_trusted(state, old) and not claude_code.is_trusted(state, new):
                problems.append(f"claude does not trust {new} in {config_dir} (it trusted {old}): "
                                f"a session started there stops at the trust question")
    return problems


def _services(manifest: Manifest, platform: Platform, launchctl: str) -> list[str]:
    """Services the cutover started, and any other installed on a switched-over machine, that are not loaded, not
    running, or keep exiting and starting again; and services declared after the cutover that are not installed."""
    done = cutover.done_steps(platform)
    switched = service_reload.is_switched_over(done)
    # A service whose reload waits for a person is named once, by _updates, with both names and the command to run.
    waiting = {label for label, entry in update_record.load(platform).get("services", {}).items()
               if entry.get("state") == service_reload.WAITING}
    problems = []
    for service in manifest.services:
        if service.stopped:
            if launchd.is_loaded(launchctl, service.label):
                problems.append(f"service loaded though declared stopped: {service.label} ({service.stopped}; "
                                f"take it out with `launchctl bootout {launchd.domain()}/{service.label}`, or remove "
                                f"`stopped` from its declaration if the stop is over)")
            continue
        if f"start:{service.label}" not in done:
            if not switched:
                continue
            if not platform.in_home(f"Library/LaunchAgents/{service.label}.plist").is_file():
                problems.append(f"service declared but never installed: {service.label} "
                                f"(`platform reload {service.label}` in front of the Mac installs and starts it)")
                continue
        shown = subprocess.run([launchctl, "print", f"{launchd.domain()}/{service.label}"],
                               capture_output=True, text=True)
        if shown.returncode != 0:
            problems.append(f"service not loaded: {service.label}")
            continue
        fields = launchd.print_fields(shown.stdout)
        through_launcher = fields.get("program") == str(platform.launcher_path())
        if service.label not in waiting:
            problems += _launcher_mismatch(service.label, service.launcher, through_launcher, fields)
        if not service.keep_alive:
            continue
        log = platform.expand(service.logs) + ".err"
        last_exit = fields.get("last exit code", "")
        failed = last_exit.lstrip("-").isdigit() and int(last_exit) != 0
        if fields.get("state") != "running":
            problems.append(f"service not running: {service.label} "
                            f"(state {fields.get('state', 'unknown')}, last exit {last_exit or 'none'}; see {log})")
        elif int(fields.get("runs", "1")) > 1 and failed:
            problems.append(f"service keeps restarting: {service.label} "
                            f"({fields['runs']} starts, last exit {last_exit}; see {log})")
    return problems


def _launcher_mismatch(label: str, declares_launcher: bool, through_launcher: bool, fields: dict[str, str]) -> list[str]:
    """The line for a service started otherwise than its declaration says, through the launcher or not."""
    if declares_launcher and not through_launcher:
        return [f"service not started through the launcher: {label} "
                f"(macOS asks for permissions in the name of {fields.get('program', 'unknown')}; "
                f"platform build, then bootout and bootstrap it)"]
    if not declares_launcher and through_launcher:
        return [f"service started through the launcher although it declares launcher = false: "
                f"{label} (its own permissions do not apply; platform build, then bootout and bootstrap it)"]
    return []


def _tailscale(manifest: Manifest) -> list[str]:
    """Where what Tailscale has open and what is declared differ, or one line when that cannot be told.

    A machine without Tailscale that declares no opening has nothing to say.
    """
    unchecked = "tailscale openings cannot be checked:"
    command = tailscale_status.find_command()
    if command is None:
        if not manifest.outside_openings and not any(service.tailscale for service in manifest.services):
            return []
        return [f"{unchecked} no {tailscale_status.COMMAND_NAME} on PATH and no {tailscale_status.APP_COMMAND}"]
    try:
        open_now = tailscale_openings.opened(tailscale_status.read(command))
    except tailscale_openings.StatusError as error:
        return [f"{unchecked} {error}"]
    return tailscale_openings.problems(manifest.services, manifest.outside_openings, open_now)


def _restart_on(manifest: Manifest) -> list[str]:
    """Auto-updated repositories whose resident services a merged change would never reach: they keep running and no
    `restart_on` names the paths whose change restarts them, so update pulls and builds but the old process stays."""
    kept = {service.tool for service in manifest.services if service.keep_alive and not service.restarts_alone()}
    return [f"auto-updated repo restarts no service: {repo.path} (it has resident services and no restart_on; "
            f"declare the paths whose change restarts them)"
            for repo in manifest.repos if repo.auto_update and repo.name in kept and not repo.restart_on]


def _tool_checks(manifest: Manifest, platform: Platform) -> list[str]:
    """What each repository's own `check` command says is wrong with how this machine uses the tool, one line per line
    it prints (a repository that is not checked out is already named as missing)."""
    problems = []
    for repo in manifest.repos:
        checkout = platform.repo_dir(repo)
        if not repo.check or repo.adopt or not _is_checkout(checkout):
            continue
        command = [platform.expand(word) for word in repo.check]
        shown = " ".join(command)
        try:
            done = subprocess.run(command, cwd=checkout, capture_output=True, text=True, timeout=TOOL_CHECK_TIMEOUT_S,
                                  env={**os.environ, "AGENT_PLATFORM_ROOT": str(platform.root)})
        except OSError as error:
            problems.append(f"tool check did not run: {repo.path} ({shown}: {error})")
            continue
        except subprocess.TimeoutExpired:
            problems.append(f"tool check did not finish: {repo.path} ({shown}: still running after "
                            f"{TOOL_CHECK_TIMEOUT_S} s, stopped)")
            continue
        if done.returncode == 0:
            continue
        lines = [line.strip() for line in done.stdout.splitlines() if line.strip()]
        if not lines:
            lines = [f"{shown} exited {done.returncode}: {done.stderr.strip()[-TOOL_CHECK_OUTPUT_TAIL:]}"]
        problems += [f"tool check: {repo.path}: {line}" for line in lines]
    return problems


def _updates(manifest: Manifest, platform: Platform) -> list[str]:
    """What `platform update` recorded that needs someone: services it left to a person or failed to install or
    reload, fetches failing, and a head that is red or does not work on this machine."""
    paths = {repo.name: repo.path for repo in manifest.repos}
    return update_lines.problems(update_record.load(platform), paths, datetime.now().astimezone())


def _hand_edits(manifest: Manifest, platform: Platform) -> list[str]:
    """Installed plists changed by hand since they last were what the declaration makes, named before a reload drops it."""
    services = update_record.load(platform).get("services", {})
    return [f"service plist changed by hand: {label} (a reload drops that change; put it in the declaration)"
            for label in service_reload.hand_edited(manifest, platform, services)]


def _entry_points(manifest: Manifest, platform: Platform) -> list[str]:
    """Links and commands in the home that do not lead where the build staged them, once a switch-over has run.

    Checked against the whole staged list, not only the steps the switch-over recorded, so an entry point
    declared after the switch-over and never installed is named too.
    """
    if not cutover.done_steps(platform):
        return []
    staged = platform.staged_dir()
    problems = []
    links_file = staged / "links.json"
    for link in json.loads(links_file.read_text(encoding="utf-8")) if links_file.is_file() else []:
        at = Path(link["at"])
        now = os.readlink(at) if at.is_symlink() else ("a file" if at.exists() else "nothing")
        if now != link["to"]:
            problems.append(f"entry point not installed: {at} leads to {now}, want {link['to']}")
    for command in manifest.commands:
        at, want = platform.in_home(f".local/bin/{command.name}"), staged / "bin" / command.name
        if want.is_file() and (not at.is_file() or at.read_bytes() != want.read_bytes()):
            problems.append(f"entry point not installed: {at} differs from {want}")
    return problems


def _shipped(manifest: Manifest, platform: Platform, name: str) -> dict[str, Path]:
    """The files the named template ships, read from its checkout in the platform."""
    template = next((repo for repo in manifest.repos if repo.name == name), None)
    if template is None:
        raise template_drift.TemplateError(f"{name} is not a repository in the manifest")
    template_dir = platform.repo_dir(template)
    if not _is_checkout(template_dir):
        raise template_drift.TemplateError(f"{name} is not checked out at {template.path}")
    return template_drift.shipped_files(template_dir)


def _is_checkout(directory: Path) -> bool:
    """Whether a git checkout sits at this path."""
    return (directory / ".git").exists()


def _git(repo: Path, *args: str) -> str:
    """One git query's output (empty on failure)."""
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else ""
