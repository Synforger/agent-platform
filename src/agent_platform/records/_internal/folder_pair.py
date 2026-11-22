"""Read two record folders and say how the second goes into the first, without changing either.

Called by sharing. Nothing here follows a symbolic link: a link is an entry like a file, equal when it points to
the same place.
"""
import filecmp
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Survey:
    """How the linked account's folder goes into the holder's, each path relative to both."""

    # Not in the holder: renamed whole, so whatever is written under one later comes back with it.
    moves: list[str] = field(default_factory=list)
    # The same file or link on both sides: the holder's stays.
    same: list[str] = field(default_factory=list)
    # A folder on both sides: empty once what is in it is dealt with.
    dirs: list[str] = field(default_factory=list)
    # Why the two cannot become one.
    conflicts: list[str] = field(default_factory=list)


def survey(linked: Path, holder: Path) -> Survey:
    """Compare the two folders all the way down; an unreadable folder or file raises."""
    found = Survey()
    _compare(linked, holder, Path(), holder.lstat().st_dev, found)
    return found


def count_files(folder: Path) -> int:
    """Files and links under `folder`, not following links (0 for a folder that is absent or is itself a link)."""
    if not is_real_dir(folder):
        return 0
    count = 0
    with os.scandir(folder) as entries:
        for entry in entries:
            count += count_files(Path(entry.path)) if entry.is_dir(follow_symlinks=False) else 1
    return count


def is_real_dir(path: Path) -> bool:
    """Whether a folder, not a link to one, sits at this path."""
    return not path.is_symlink() and path.is_dir()


def is_there(path: Path) -> bool:
    """Whether anything sits at this path, a link that leads nowhere included."""
    return os.path.lexists(path)


def _compare(linked: Path, holder: Path, inside: Path, device: int, found: Survey) -> None:
    """Sort each entry of one folder into the survey, and go down where both sides have a folder."""
    for source in sorted((linked / inside).iterdir()):
        relative = inside / source.name
        target = holder / relative
        if source.lstat().st_dev != device or (is_there(target) and target.lstat().st_dev != device):
            found.conflicts.append(f"on another disk: {relative}")
        elif not is_there(target):
            found.moves.append(str(relative))
        elif is_real_dir(source) and is_real_dir(target):
            found.dirs.append(str(relative))
            _compare(linked, holder, relative, device, found)
        elif _is_same_leaf(source, target):
            found.same.append(str(relative))
        else:
            found.conflicts.append(f"differs between the two accounts: {relative}")


def _is_same_leaf(source: Path, target: Path) -> bool:
    """Whether two entries are one file's content, or two links to one place."""
    source_mode, target_mode = source.lstat().st_mode, target.lstat().st_mode
    if stat.S_ISLNK(source_mode) and stat.S_ISLNK(target_mode):
        return os.readlink(source) == os.readlink(target)
    return stat.S_ISREG(source_mode) and stat.S_ISREG(target_mode) and filecmp.cmp(source, target, shallow=False)
