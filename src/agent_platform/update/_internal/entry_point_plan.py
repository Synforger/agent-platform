"""Judge what to do with one link or command of the declaration, from what is in the home at its place.

Called by entry_points.py; it reads no file and runs nothing, so the tests call it directly.
"""
from dataclasses import dataclass

# What was found at the place: nothing, a symbolic link, a regular file, or anything else (a folder, a socket).
NOTHING = "nothing"
LINK = "link"
FILE = "file"
OTHER = "other"

# What to do about it: put the declared thing in, find it already there, or leave what is there and say so.
PLACE = "place"
SAME = "same"
LEAVE = "leave"


@dataclass(frozen=True)
class Found:
    """What lies at the place an entry point belongs: its kind, where a link leads, and the bytes of a file."""

    kind: str
    target: str = ""
    content: bytes = b""


@dataclass(frozen=True)
class Verdict:
    """What to do about one entry point; `reason` says why it is left, and is empty for the other two."""

    action: str
    reason: str = ""


def judge_link(found: Found, want_target: str) -> Verdict:
    """The verdict for a declared link that must lead to `want_target`."""
    if found.kind == NOTHING:
        return Verdict(PLACE)
    if found.kind == LINK:
        if found.target == want_target:
            return Verdict(SAME)
        return Verdict(LEAVE, f"leads to {found.target}, the declaration wants {want_target}")
    return Verdict(LEAVE, f"is {_described(found)}, the declaration wants a link to {want_target}")


def judge_command(found: Found, want_content: bytes) -> Verdict:
    """The verdict for a declared command whose script must hold `want_content`."""
    if found.kind == NOTHING:
        return Verdict(PLACE)
    if found.kind == FILE:
        if found.content == want_content:
            return Verdict(SAME)
        return Verdict(LEAVE, "holds another script than the declaration makes (written by hand, or by an older one)")
    return Verdict(LEAVE, f"is {_described(found)}, the declaration wants the command's script")


def _described(found: Found) -> str:
    """What a place that holds the wrong kind of thing holds, in words."""
    if found.kind == LINK:
        return f"a link to {found.target}"
    return "a file" if found.kind == FILE else "something that is not a plain file, or cannot be read"
