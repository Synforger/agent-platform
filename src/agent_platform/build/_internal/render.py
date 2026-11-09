"""Turn manifest entries into what gets installed: launchd plists and command scripts.

Pure functions over the manifest and a Platform; build.py writes their results.

A service or command of a tool with an environment runs the environment's own executable ({env}/bin/...), not
`uv run`. `uv run` finds the platform environment only through UV_PROJECT_ENVIRONMENT, and every process the
service starts inherits that variable: a terminal it opens would then point another project's `uv run` at the
service's environment and rebuild it. Without the variable, `uv run` would build a second environment in the
repository instead, so a tool with an environment that starts from {uv} is refused.

launchd starts every service through the platform's launcher, so macOS asks for permissions in the launcher's name
and not in that of a Python that changes with each release (see launcher.c). A service that declares
`launcher = false` keeps a permission of its own and is started directly.

A service that declares `process_type` gets launchd's ProcessType; one that does not keeps launchd's default.
"""
from pathlib import Path

from agent_platform.core.manifest import CommandEntry, Manifest, ServiceEntry
from agent_platform.core.platform import Platform

SERVICE_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
UV_PLACEHOLDER = "{uv}"
PROCESS_TYPES = ("Background", "Standard", "Adaptive", "Interactive")
ENV_PLACEHOLDER = "{env}"


class RenderError(ValueError):
    """A service or command that cannot be written as declared."""


def plist(service: ServiceEntry, manifest: Manifest, platform: Platform, uv: str) -> dict:
    """The launchd plist (as a dict for plistlib) for one service."""
    if service.process_type is not None and service.process_type not in PROCESS_TYPES:
        raise RenderError(f"service {service.label}: process_type {service.process_type!r} is not one of "
                          f"{', '.join(PROCESS_TYPES)}")
    env = _env_dir(service.tool, f"service {service.label}", service.program, manifest, platform)
    logs = platform.expand(service.logs, uv, env)
    launcher = [str(platform.launcher_path())] if service.launcher else []
    body = {
        "Label": service.label,
        "ProgramArguments": [*launcher, *(platform.expand(part, uv, env) for part in service.program)],
        "WorkingDirectory": platform.expand(service.working_directory, uv, env),
        "EnvironmentVariables": {"PATH": SERVICE_PATH, "AGENT_PLATFORM_ROOT": str(platform.root)},
        "StandardOutPath": logs + ".out",
        "StandardErrorPath": logs + ".err",
        "RunAtLoad": service.keep_alive or service.interval is not None,
        "KeepAlive": service.keep_alive,
    }
    if service.calendar:
        body["StartCalendarInterval"] = dict(service.calendar)
    if service.interval is not None:
        body["StartInterval"] = service.interval
    if service.process_type is not None:
        body["ProcessType"] = service.process_type
    return body


def command_script(command: CommandEntry, manifest: Manifest, platform: Platform) -> str:
    """The shell script written into ~/.local/bin for one command: the tool's entry point in its environment."""
    env = platform.env_dir(manifest, command.tool)
    if not any(repo.name == command.tool and repo.env for repo in manifest.repos):
        raise RenderError(f"command {command.name}: {command.tool} has no environment to run {command.run[0]} from")
    run = " ".join(_quote(part) for part in (str(env / "bin" / command.run[0]), *command.run[1:]))
    return (
        "#!/bin/sh\n"
        f"# Runs {command.tool}'s `{command.run[0]}` from its platform environment (written by `platform build`).\n"
        f"export AGENT_PLATFORM_ROOT={_quote(str(platform.root))}\n"
        f"exec {run} \"$@\"\n"
    )


def _env_dir(tool: str, what: str, program: tuple[str, ...], manifest: Manifest, platform: Platform) -> Path | None:
    """The tool's environment for {env}, or None for a tool without one; refuses the forms that cannot run."""
    has_env = any(repo.name == tool and repo.env for repo in manifest.repos)
    words = " ".join(program)
    if has_env and UV_PLACEHOLDER in words:
        raise RenderError(f"{what}: {tool} has an environment, so start it from {ENV_PLACEHOLDER}/bin/<entry point> "
                          f"instead of {UV_PLACEHOLDER} run (uv run would hand its environment to everything the "
                          f"service starts)")
    if not has_env and ENV_PLACEHOLDER in words:
        raise RenderError(f"{what}: {tool} has no environment for {ENV_PLACEHOLDER}")
    return platform.env_dir(manifest, tool) if has_env else None


def _quote(text: str) -> str:
    """Single-quote a word for /bin/sh."""
    return "'" + text.replace("'", "'\"'\"'") + "'"
