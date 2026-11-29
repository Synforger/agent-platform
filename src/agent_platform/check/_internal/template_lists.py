"""Read the lines of a template's sync list: which paths it ships, and which a repository keeps as its own.

Called by template_drift.py; it works on text and path strings only and touches no file.
"""
COMMENT_MARK = "#"
DECLARED_NOT_SYNCED = "!"
ADDED_WHEN_MISSING = "?"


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


def base_entries(text: str) -> list[str]:
    """The paths a `paths.base.txt` ships: plain lines only.

    A `!` line is not copied and a `?` line is added only when missing and is the repository's own after that,
    so neither is held to the template's version.
    """
    entries = []
    for line in text.splitlines():
        entry = line.split(COMMENT_MARK, 1)[0].strip()
        if entry and not entry.startswith((DECLARED_NOT_SYNCED, ADDED_WHEN_MISSING)):
            entries.append(entry)
    return entries


def declared_own(text: str) -> list[str]:
    """The paths a repository's `template-paths.txt` keeps as its own (its `!` lines)."""
    paths = []
    for line in text.splitlines():
        entry = line.split(COMMENT_MARK, 1)[0].strip()
        if entry.startswith(DECLARED_NOT_SYNCED):
            paths.append(entry[len(DECLARED_NOT_SYNCED):].strip())
    return paths
