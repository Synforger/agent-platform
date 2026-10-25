"""Talk about launchd the way every step does: the user's domain, and what `launchctl print` says.

Used by cutover, check and update; it runs nothing itself.
"""
import os


def domain() -> str:
    """The user's launchd domain, where LaunchAgents run."""
    return f"gui/{os.getuid()}"


def print_fields(text: str) -> dict[str, str]:
    """The top-level `name = value` lines of `launchctl print` (nested blocks are left out)."""
    fields = {}
    for line in text.splitlines():
        if line.startswith("\t") and not line.startswith("\t\t") and " = " in line:
            name, value = line.strip().split(" = ", 1)
            fields.setdefault(name, value)
    return fields
