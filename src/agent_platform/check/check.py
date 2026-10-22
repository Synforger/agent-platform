"""Check a built platform against its manifest: list what is missing or wrong, and count each repository's drift from its template.

Called by `platform check`; it reads the platform and runs read-only git and Python probes.
"""
import json
import subprocess
from pathlib import Path

from agent_platform.check._internal import template_drift
from agent_platform.core.manifest import Manifest
from agent_platform.core.platform import Platform


def check_build(manifest: Manifest, platform: Platform) -> list[str]:
    """Every problem found, one line each (an empty list means the build is whole)."""
    problems = []
    problems += _folders(manifest, platform)
    problems += _repos(manifest, platform)
    problems += _envs(manifest, platform)
    problems += _staged(manifest, platform)
    problems += _templates(manifest, platform)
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
