"""Read the lines of a template's sync list: which paths it ships and which paths rsync would skip.

Called by template_drift.py; it works on text and path strings only and touches no file.
"""
import re
from fnmatch import fnmatchcase

COMMENT_MARK = "#"
DECLARED_NOT_SYNCED = "!"
EXCLUDE_FLAG = re.compile(r'--exclude=([^"\s]+)')


def synced_entries(text: str) -> list[str]:
    """The paths a `.synced-paths.txt` ships (comments, blank lines and `!` declarations dropped).

    A path ending in `/` stands for the whole folder.
    """
    entries = []
    for line in text.splitlines():
        entry = line.split(COMMENT_MARK, 1)[0].strip()
        if entry and not entry.startswith(DECLARED_NOT_SYNCED):
            entries.append(entry)
    return entries


def core_excludes(script_text: str) -> list[str]:
    """The `--exclude=` patterns of an install script, in the order they are written."""
    return EXCLUDE_FLAG.findall(script_text)


def is_excluded(path: str, patterns: list[str]) -> bool:
    """Whether rsync would skip `path` (relative, `/`-separated) under these `--exclude=` patterns.

    A pattern without `/` matches one name at any depth; one with `/` matches the end of the path;
    a trailing `/` limits it to folders; a matched folder takes everything under it.
    """
    parts = path.split("/")
    for depth in range(1, len(parts) + 1):
        walked = "/".join(parts[:depth])
        is_folder = depth < len(parts)
        for pattern in patterns:
            if pattern.endswith("/") and not is_folder:
                continue
            bare = pattern.rstrip("/")
            if "/" in bare:
                matched = fnmatchcase(walked, bare) or fnmatchcase(walked, f"*/{bare}")
            else:
                matched = fnmatchcase(parts[depth - 1], bare)
            if matched:
                return True
    return False
