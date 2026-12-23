"""Build a platform beside whatever runs now: folders, clones, environments, and the staged entry points.

Called by `platform build`. It writes only under the platform root; the user's home is left as it is until
`platform cutover` installs what is staged here.
"""
import hashlib
import json
import os
import plistlib
import shutil
import subprocess
import tomllib
from pathlib import Path

from agent_platform.build._internal import render
from agent_platform.core.manifest import Manifest, RepoEntry, ServiceEntry
from agent_platform.core.platform import Platform

CLONE_SETTINGS = "config/platform/clone.toml"
LAUNCHER_SOURCE = Path(__file__).parent / "_internal" / "launcher.c"
LAUNCHER_IDENTIFIER = "com.synforger.agent-platform"


class BuildError(RuntimeError):
    """A step of the build failed; the message names the step and the item."""


def build(manifest: Manifest, platform: Platform, *, envs: bool = True) -> list[str]:
    """Run every build step and return one line per thing done."""
    uv = shutil.which("uv") or "uv"
    lines = make_folders(manifest, platform)
    lines += clone_repos(manifest, platform)
    if envs:
        lines += sync_envs(manifest, platform, uv)
        lines += prepare_repos(manifest, platform)
        lines += [prepare_service(manifest, platform, service) for service in manifest.services
                  if service.prepare and not service.stopped]
    lines += build_launcher(platform)
    try:
        lines += stage(manifest, platform, uv)
    except render.RenderError as error:
        raise BuildError(str(error)) from error
    return lines


def make_folders(manifest: Manifest, platform: Platform) -> list[str]:
    """Create the top-level folders."""
    lines = []
    for folder in manifest.folders:
        path = platform.root / folder
        if not path.is_dir():
            path.mkdir(parents=True)
            lines.append(f"folder  {folder}/")
    return lines


def clone_repos(manifest: Manifest, platform: Platform) -> list[str]:
    """Clone every repository that is neither adopted nor already there."""
    rewrites = _clone_rewrites(platform)
    lines = []
    for repo in manifest.repos:
        target = platform.repo_dir(repo)
        if repo.adopt or not repo.url:
            lines.append(f"adopt   {repo.path} (moved in by cutover from {repo.adopt})")
            continue
        if (target / ".git").exists():
            lines.append(f"present {repo.path}")
            continue
        if target.exists() and any(target.iterdir()):
            raise BuildError(f"clone {repo.name}: {target} exists and is not a git checkout")
        _run(["git", "clone", "-q", "-b", repo.branch, _rewrite(repo.url, rewrites), str(target)], f"clone {repo.name}")
        lines.append(f"clone   {repo.path} ({repo.branch})")
    return lines


def sync_envs(manifest: Manifest, platform: Platform, uv: str) -> list[str]:
    """Build each tool's environment at <root>/envs/<tool>/ with uv."""
    return [sync_env(manifest, platform, repo, uv) for repo in manifest.repos if repo.env and not repo.adopt]


def sync_env(manifest: Manifest, platform: Platform, repo: RepoEntry, uv: str) -> str:
    """Bring one tool's environment in line with its pyproject.toml and uv.lock, and return the line for it."""
    project = platform.repo_dir(repo)
    if not (project / "pyproject.toml").is_file():
        raise BuildError(f"env {repo.name}: {project} has no pyproject.toml")
    environment = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(platform.env_dir(manifest, repo.name))}
    extras = [flag for extra in repo.extras for flag in ("--extra", extra)]
    _run([uv, "sync", "-q", "--project", str(project), *extras], f"env {repo.name}", environment)
    return f"env     {manifest.envs}/{repo.name}/" + (f" (+{', '.join(repo.extras)})" if repo.extras else "")


def prepare_repos(manifest: Manifest, platform: Platform) -> list[str]:
    """Run each repository's `prepare` command (e.g. building a web front end) in the repository, in its environment."""
    return [prepare_repo(manifest, platform, repo) for repo in manifest.repos if repo.prepare and not repo.adopt]


def prepare_repo(manifest: Manifest, platform: Platform, repo: RepoEntry) -> str:
    """Run one repository's `prepare` command in the repository and its environment, and return the line for it."""
    environment = {**os.environ, "AGENT_PLATFORM_ROOT": str(platform.root)}
    if repo.env:
        environment["UV_PROJECT_ENVIRONMENT"] = str(platform.env_dir(manifest, repo.name))
    done = subprocess.run(list(repo.prepare), cwd=platform.repo_dir(repo), capture_output=True, text=True,
                          env=environment)
    if done.returncode != 0:
        raise BuildError(f"prepare {repo.name}: {' '.join(repo.prepare)} exited {done.returncode}: "
                         f"{(done.stderr or done.stdout).strip()[-500:]}")
    return f"prepare {repo.path} ({' '.join(repo.prepare)})"


def prepare_service(manifest: Manifest, platform: Platform, service: ServiceEntry) -> str:
    """Run one service's `prepare` command in its tool's checkout, and return the line for it."""
    checkout = next((platform.repo_dir(repo) for repo in manifest.repos if repo.name == service.tool), None)
    if checkout is None:
        raise BuildError(f"prepare {service.label}: no repository is named {service.tool}")
    command = [platform.expand(word) for word in service.prepare]
    done = subprocess.run(command, cwd=checkout, capture_output=True, text=True,
                          env={**os.environ, "AGENT_PLATFORM_ROOT": str(platform.root)})
    if done.returncode != 0:
        raise BuildError(f"prepare {service.label}: {' '.join(command)} exited {done.returncode}: "
                         f"{(done.stderr or done.stdout).strip()[-500:]}")
    return f"prepare {service.label} ({' '.join(service.prepare)})"


def build_launcher(platform: Platform) -> list[str]:
    """Compile the program launchd starts each service through, unless the one in place came from this source.

    macOS keeps its permissions against the binary's signature, and a newer compiler alone can change that, so a
    binary made from the same source stays as it is.
    """
    target = platform.launcher_path()
    record = target.with_name(f"{target.name}.source-sha256")
    source_hash = hashlib.sha256(LAUNCHER_SOURCE.read_bytes()).hexdigest()
    shown = target.relative_to(platform.root)
    if target.is_file() and record.is_file() and record.read_text(encoding="utf-8").strip() == source_hash:
        return [f"present {shown}"]
    if shutil.which("clang") is None:
        raise BuildError("launcher: clang not found (xcode-select --install puts it on this machine)")
    target.parent.mkdir(parents=True, exist_ok=True)
    fresh = target.with_name(f"{target.name}.new")
    _run(["clang", "-Os", "-Wall", "-Wextra", "-Werror", "-o", str(fresh), str(LAUNCHER_SOURCE)], "launcher")
    _run(["codesign", "--force", "--sign", "-", "--identifier", LAUNCHER_IDENTIFIER, str(fresh)], "launcher")
    fresh.replace(target)
    record.write_text(source_hash + "\n", encoding="utf-8")
    return [f"built   {shown}"]


def stage(manifest: Manifest, platform: Platform, uv: str) -> list[str]:
    """Write the plists, command scripts and the link list that cutover installs."""
    (platform.staged_dir() / "launchd").mkdir(parents=True, exist_ok=True)
    lines = []
    for service in manifest.services:
        lines.append(f"staged  launchd/{stage_service(service, manifest, platform, uv).name}")
    return lines + stage_commands(manifest, platform) + stage_links(manifest, platform)


def stage_commands(manifest: Manifest, platform: Platform) -> list[str]:
    """Write each declared command's script under staged/bin/, which cutover and `platform update` put into the home."""
    folder = platform.staged_dir() / "bin"
    folder.mkdir(parents=True, exist_ok=True)
    lines = []
    for command in manifest.commands:
        path = folder / command.name
        path.write_text(render.command_script(command, manifest, platform), encoding="utf-8")
        path.chmod(0o755)
        lines.append(f"staged  bin/{command.name}")
    return lines


def stage_links(manifest: Manifest, platform: Platform) -> list[str]:
    """Write the list of declared links (where in the home, where into the platform) to staged/links.json."""
    staged = platform.staged_dir()
    staged.mkdir(parents=True, exist_ok=True)
    links = [{"at": str(platform.in_home(link.at)), "to": str(platform.root / link.to)} for link in manifest.links]
    (staged / "links.json").write_text(json.dumps(links, indent=2) + "\n", encoding="utf-8")
    return [f"staged  links.json ({len(links)} links)"]


def stage_service(service: ServiceEntry, manifest: Manifest, platform: Platform, uv: str) -> Path:
    """Write one service's plist under staged/launchd/ and return its path."""
    body = render.plist(service, manifest, platform, uv)
    # launchd does not create the folders a job runs and logs in. The ones in a role's folder (state, cache, ...)
    # are made here; a repository's folder is left to its clone or to the cutover that moves it in.
    for folder in (Path(body["WorkingDirectory"]), Path(body["StandardOutPath"]).parent):
        if any(folder.is_relative_to(platform.root / role) for role in manifest.roles):
            folder.mkdir(parents=True, exist_ok=True)
    path = platform.staged_dir() / "launchd" / f"{service.label}.plist"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps(body))
    return path


def _clone_rewrites(platform: Platform) -> list[tuple[str, str]]:
    """This machine's URL rewrites (e.g. an SSH host alias per account), from config/platform/clone.toml."""
    path = platform.root / CLONE_SETTINGS
    if not path.is_file():
        return []
    with path.open("rb") as handle:
        return [(rule["from"], rule["to"]) for rule in tomllib.load(handle).get("rewrite", [])]


def _rewrite(url: str, rewrites: list[tuple[str, str]]) -> str:
    """Apply the first rewrite whose prefix matches."""
    for prefix, replacement in rewrites:
        if url.startswith(prefix):
            return replacement + url[len(prefix):]
    return url


def _run(command: list[str], step: str, environment: dict[str, str] | None = None) -> None:
    """Run one command and turn a failure into a BuildError naming the step."""
    done = subprocess.run(command, capture_output=True, text=True, env=environment)
    if done.returncode != 0:
        raise BuildError(f"{step}: {' '.join(command)} exited {done.returncode}: {done.stderr.strip()[-500:]}")
