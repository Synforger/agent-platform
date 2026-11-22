"""Compare a service's installed plist with the one its declaration makes, and say how they differ.

Called by service_reload.py; it reads no file and runs nothing, so the tests call it directly.
"""
import hashlib
import plistlib

SAME = "same"
NAME = "name"
CHANGED = "changed"


def program_name(plist: dict | None) -> str:
    """The first word of `ProgramArguments`: the program macOS judges permissions by (empty when there is none)."""
    arguments = plist.get("ProgramArguments") if plist else None
    return str(arguments[0]) if arguments else ""


def content_key(plist: dict | None) -> str:
    """A digest of the contents, the same whatever the file's format (empty when the plist could not be read)."""
    return hashlib.sha256(plistlib.dumps(plist, sort_keys=True)).hexdigest() if plist is not None else ""


def drops_hand_edit(installed: dict | None, desired: dict | None, aligned_key: str) -> bool:
    """Whether a reload to `desired` would lose a change made to the installed plist outside the declaration.

    `aligned_key` is the content key from the last time the installed plist was what the declaration made. Without
    one nothing is known, so nothing is claimed.
    """
    return bool(aligned_key) and installed != desired and content_key(installed) != aligned_key


def compare(installed: dict | None, desired: dict) -> str:
    """`same` when the contents are equal, `name` when the program macOS judges permissions by differs, else `changed`.

    An installed plist that could not be read (None) counts as a different name: nothing is known about what it
    started, so it is left to a person.
    """
    if installed == desired:
        return SAME
    return NAME if program_name(installed) != program_name(desired) else CHANGED
