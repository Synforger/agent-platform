"""Check a built platform against its manifest: list what is missing or wrong, and count each repository's drift from its template.

Called by `platform check`; it reads the platform and runs read-only git, Python and launchctl probes.
"""
import json
import os
import subprocess
from pathlib import Path

from agent_platform.check._internal import template_drift
from agent_platform.core import claude_code
from agent_platform.core.manifest import Manifest
from agent_platform.core.platform import Platform
from agent_platform.cutover import cutover


def check_build(manifest: Manifest, platform: Platform, *, launchctl: str = "launchctl") -> list[str]:
    """Every problem found, one line each (an empty list means the build is whole)."""
    problems = []
    problems += _folders(manifest, platform)
    problems += _repos(manifest, platform)
    problems += _envs(manifest, platform)
    problems += _staged(manifest, platform)
    problems += _templates(manifest, platform)
    problems += _trust(platform)
    problems += _services(manifest, platform, launchctl)
    return problems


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
    """Services the cutover started that are not loaded, not running, or keep exiting and starting again."""
    done = cutover.done_steps(platform)
    problems = []
    for service in manifest.services:
        if f"start:{service.label}" not in done:
            continue
        shown = subprocess.run([launchctl, "print", f"gui/{os.getuid()}/{service.label}"],
                               capture_output=True, text=True)
        if shown.returncode != 0:
            problems.append(f"service not loaded: {service.label}")
            continue
        fields = _launchd_fields(shown.stdout)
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


def _launchd_fields(text: str) -> dict[str, str]:
    """The top-level `name = value` lines of `launchctl print` (nested blocks are left out)."""
    fields = {}
    for line in text.splitlines():
        if line.startswith("\t") and not line.startswith("\t\t") and " = " in line:
            name, value = line.strip().split(" = ", 1)
            fields.setdefault(name, value)
    return fields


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
