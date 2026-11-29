"""Read and write the declarations of the template sync: the list of shipped paths, the repository's
exclusions and the lock. Imported by `sync.py`, `check_drift.py`, the template's `init.py` and the
template's own list check.

A shipped file is identified by its git mode and blob, the pair `git ls-files -s` prints.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path, PurePosixPath
from typing import NamedTuple

# Where the three declarations live, from a repository's root.
PATH_LIST = ".tooling/template/paths.base.txt"
REPO_EXCLUSIONS = ".tooling/repo/template-paths.txt"
LOCK = ".tooling/repo/template-lock.txt"

COMMIT_PREFIX = "# template: "
EXCLUDED_MARK = "!"
ADD_IF_MISSING_MARK = "?"
REGULAR_MODE = "100644"
EXECUTABLE_MODE = "100755"
SYMLINK_MODE = "120000"


class Entry(NamedTuple):
    """One file as git records it."""

    mode: str
    blob: str


class PathList(NamedTuple):
    """The template's list: the shipped paths, and the two marked kinds with the reason of each."""

    shipped: tuple[str, ...]
    excluded: dict[str, str]
    add_if_missing: dict[str, str]


class Lock(NamedTuple):
    """The record of the last sync: the template's commit when it was known, and each shipped file."""

    commit: str | None
    entries: dict[str, Entry]


class DeclarationError(Exception):
    """A declaration cannot be read; `problems` holds one line for each fault."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


def is_plain_path(path: str) -> bool:
    """Whether a path stays inside the repository: relative, without `.`, `..` or `.git` parts."""
    if not path or path.startswith(("/", "~")) or path.endswith("/") or "\\" in path:
        return False
    return all(part not in ("", ".", "..", ".git") for part in path.split("/"))


def _declaration_lines(text: str) -> list[tuple[int, str]]:
    """The lines that declare something, numbered: blank lines and comment lines are left out."""
    return [(number, line.strip()) for number, line in enumerate(text.splitlines(), 1)
            if line.strip() and not line.lstrip().startswith("#")]


def _marked_line(line: str) -> tuple[str, str]:
    """The path and the reason of a line `<mark><path>  # <reason>`; the reason is empty when not written."""
    path, _, reason = line[1:].partition("#")
    return path.strip(), reason.strip()


def parse_path_list(text: str, source: str = PATH_LIST) -> PathList:
    """Read the template's list: `<path>`, `!<path>  # <reason>` or `?<path>  # <reason>` on each line."""
    shipped: list[str] = []
    excluded: dict[str, str] = {}
    add_if_missing: dict[str, str] = {}
    seen: set[str] = set()
    problems: list[str] = []
    for number, line in _declaration_lines(text):
        mark = line[0] if line[0] in (EXCLUDED_MARK, ADD_IF_MISSING_MARK) else ""
        path, reason = _marked_line(line) if mark else (line, "")
        where = f"{source}:{number}"
        if "#" in path or not is_plain_path(path):
            problems.append(f"{where}: not a file path from the repository's root: {line}")
        elif path in seen:
            problems.append(f"{where}: {path} is listed twice")
        elif mark and not reason:
            problems.append(f"{where}: write why after the line (`{mark}{path}  # <reason>`)")
        elif mark == EXCLUDED_MARK:
            excluded[path] = reason
        elif mark == ADD_IF_MISSING_MARK:
            add_if_missing[path] = reason
        else:
            shipped.append(path)
        seen.add(path)
    if problems:
        raise DeclarationError(problems)
    return PathList(tuple(shipped), excluded, add_if_missing)


def parse_repo_exclusions(text: str, source: str = REPO_EXCLUSIONS) -> dict[str, str]:
    """Read a repository's exclusions, `!<path>  # <reason>` on each line; return path to reason."""
    exclusions: dict[str, str] = {}
    problems: list[str] = []
    for number, line in _declaration_lines(text):
        where = f"{source}:{number}"
        if not line.startswith(EXCLUDED_MARK):
            problems.append(f"{where}: only `!<path>  # <reason>` lines are read here: {line}")
            continue
        path, reason = _marked_line(line)
        if not is_plain_path(path):
            problems.append(f"{where}: not a file path from the repository's root: {line}")
        elif not reason:
            problems.append(f"{where}: the exclusion of {path} has no reason (`!{path}  # <reason>`)")
        else:
            exclusions[path] = reason
    if problems:
        raise DeclarationError(problems)
    return exclusions


def parse_lock(text: str, source: str = LOCK) -> Lock:
    """Read a lock: an optional `# template: <commit>` line, then `<mode> <blob> <path>` lines."""
    commit = None
    entries: dict[str, Entry] = {}
    problems: list[str] = []
    for line in text.splitlines():
        if line.startswith(COMMIT_PREFIX):
            commit = line[len(COMMIT_PREFIX):].strip()
    for number, line in _declaration_lines(text):
        fields = line.split(" ", 2)
        if len(fields) != 3 or not is_plain_path(fields[2]):
            problems.append(f"{source}:{number}: not `<mode> <blob> <path>`: {line}")
            continue
        entries[fields[2]] = Entry(fields[0], fields[1])
    if problems:
        raise DeclarationError(problems)
    return Lock(commit, entries)


def format_lock(lock: Lock) -> str:
    """The text of a lock file, its entries in the order of their paths."""
    lines = [f"{COMMIT_PREFIX}{lock.commit}"] if lock.commit else []
    lines.extend(f"{entry.mode} {entry.blob} {path}" for path, entry in sorted(lock.entries.items()))
    return "".join(f"{line}\n" for line in lines)


def git(root: Path, *arguments: str) -> str:
    """The output of a git command run in `root`; raise `subprocess.CalledProcessError` when it fails."""
    return subprocess.run(["git", "-C", str(root), "-c", "core.quotePath=false", *arguments],
                          check=True, capture_output=True, encoding="utf-8").stdout


def work_tree_mode(path: Path) -> str:
    """The mode git would record for a file of the work tree."""
    if path.is_symlink():
        return SYMLINK_MODE
    return EXECUTABLE_MODE if os.stat(path).st_mode & 0o100 else REGULAR_MODE


def work_tree_entries(root: Path, paths: list[str]) -> dict[str, Entry]:
    """The mode and blob of each of `paths` that is a file under `root`; a missing path is left out."""
    present = [path for path in paths if (root / path).is_file()]
    if not present:
        return {}
    # As arguments: git reads these from `root`, while paths on standard input are read from the repository's top.
    blobs = git(root, "hash-object", "--", *present).split()
    # Where the file system has no executable bit (`core.filemode=false`), git keeps the mode in the index.
    kept = {} if _reads_file_modes(root) else index_entries(root)
    return {path: Entry(kept[path].mode if path in kept else work_tree_mode(root / path), blob)
            for path, blob in zip(present, blobs)}


def _reads_file_modes(root: Path) -> bool:
    """Whether git takes the executable bit from the files of this repository."""
    answer = subprocess.run(["git", "-C", str(root), "config", "--type=bool", "core.filemode"],
                            capture_output=True, encoding="utf-8")
    return answer.stdout.strip() != "false"


def index_entries(root: Path) -> dict[str, Entry]:
    """The mode and blob of each file the index holds. A path in conflict gets the mode `unmerged`."""
    entries: dict[str, Entry] = {}
    for record in git(root, "ls-files", "--stage", "-z").split("\0"):
        if not record:
            continue
        head, _, path = record.partition("\t")
        mode, blob, stage = head.split()
        entries[path] = Entry(mode if stage == "0" else "unmerged", blob)
    return entries
