"""Compare a service's installed plist with the one its declaration makes, and say how they differ.

Called by service_reload.py; it reads no file and runs nothing, so the tests call it directly.
"""
SAME = "same"
NAME = "name"
CHANGED = "changed"


def program_name(plist: dict | None) -> str:
    """The first word of `ProgramArguments`: the program macOS judges permissions by (empty when there is none)."""
    arguments = plist.get("ProgramArguments") if plist else None
    return str(arguments[0]) if arguments else ""


def compare(installed: dict | None, desired: dict) -> str:
    """`same` when the contents are equal, `name` when the program macOS judges permissions by differs, else `changed`.

    An installed plist that could not be read (None) counts as a different name: nothing is known about what it
    started, so it is left to a person.
    """
    if installed == desired:
        return SAME
    return NAME if program_name(installed) != program_name(desired) else CHANGED
