"""Turn manifest entries into what gets installed: launchd plists and command scripts.

Pure functions over the manifest and a Platform; build.py writes their results.
"""
from agent_platform.manifest import CommandEntry, Manifest, ServiceEntry
from agent_platform.platform import Platform

SERVICE_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def plist(service: ServiceEntry, manifest: Manifest, platform: Platform, uv: str) -> dict:
    """The launchd plist (as a dict for plistlib) for one service."""
    environment = {"PATH": SERVICE_PATH, "AGENT_PLATFORM_ROOT": str(platform.root)}
    if any(repo.name == service.tool and repo.env for repo in manifest.repos):
        environment["UV_PROJECT_ENVIRONMENT"] = str(platform.env_dir(manifest, service.tool))
    logs = platform.expand(service.logs, uv)
    body = {
        "Label": service.label,
        "ProgramArguments": [platform.expand(part, uv) for part in service.program],
        "WorkingDirectory": platform.expand(service.working_directory, uv),
        "EnvironmentVariables": environment,
        "StandardOutPath": logs + ".out",
        "StandardErrorPath": logs + ".err",
        "RunAtLoad": service.keep_alive or service.interval is not None,
        "KeepAlive": service.keep_alive,
    }
    if service.calendar:
        body["StartCalendarInterval"] = dict(service.calendar)
    if service.interval is not None:
        body["StartInterval"] = service.interval
    return body


def command_script(command: CommandEntry, manifest: Manifest, platform: Platform, uv: str) -> str:
    """The shell script written into ~/.local/bin for one command."""
    repo = next(repo for repo in manifest.repos if repo.name == command.tool)
    run = " ".join(_quote(part) for part in command.run)
    return (
        "#!/bin/sh\n"
        f"# Runs {command.tool}'s `{command.run[0]}` in its platform environment (written by `platform build`).\n"
        f"export AGENT_PLATFORM_ROOT={_quote(str(platform.root))}\n"
        f"export UV_PROJECT_ENVIRONMENT={_quote(str(platform.env_dir(manifest, command.tool)))}\n"
        f"exec {_quote(uv)} run -q --project {_quote(str(platform.repo_dir(repo)))} {run} \"$@\"\n"
    )


def _quote(text: str) -> str:
    """Single-quote a word for /bin/sh."""
    return "'" + text.replace("'", "'\"'\"'") + "'"
