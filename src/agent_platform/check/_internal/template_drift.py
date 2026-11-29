"""Count how far a repository is from the template it was made from: files missing, different and the same.

Called by check.py. It reads the template's folder and the repository's folder and writes nothing.

The template's own sync list says which files it ships, and the template is the authority on how that list reads.
agent-template keeps it in `.synced-paths.txt` (paths under `src/`). personal-template keeps it in
`_core/.tooling/template/paths.base.txt` (paths under `_core/`; its header says how a line reads), and a repository
made from it keeps the shipped files it holds as its own as `!` lines in `.tooling/repo/template-paths.txt`, which
are not counted. A template with neither list is a problem, so a change of the list's form is said, not skipped.
"""
import filecmp
from dataclasses import dataclass
from pathlib import Path

from agent_platform.check._internal import template_lists

SYNCED_PATHS_FILE = ".synced-paths.txt"
SYNCED_SOURCE = "src"
CORE_DIR = "_core"
CORE_PATH_LIST = "_core/.tooling/template/paths.base.txt"
REPO_EXCLUSIONS = ".tooling/repo/template-paths.txt"


class TemplateError(Exception):
    """A template that is not in the manifest, or whose folder has no sync list this code can read."""


@dataclass(frozen=True)
class TemplateDrift:
    """How many of a template's files a repository lacks, has changed, and has as they are."""

    missing: int
    differ: int
    same: int


def shipped_files(template_dir: Path) -> dict[str, Path]:
    """Every file the template ships: its path in a repository made from it -> the file in the template."""
    synced_paths = template_dir / SYNCED_PATHS_FILE
    if synced_paths.is_file():
        return _synced_files(template_dir, synced_paths)
    path_list = template_dir / CORE_PATH_LIST
    if path_list.is_file():
        return _core_files(template_dir / CORE_DIR, path_list)
    raise TemplateError(f"{template_dir.name} has neither {SYNCED_PATHS_FILE} nor {CORE_PATH_LIST}")


def drift(repo_dir: Path, shipped: dict[str, Path]) -> TemplateDrift:
    """Compare a repository with the files its template ships, leaving out the ones it declares its own."""
    kept = repo_dir / REPO_EXCLUSIONS
    own = set(template_lists.declared_own(kept.read_text(encoding="utf-8"))) if kept.is_file() else set()
    missing = differ = same = 0
    for path, source in shipped.items():
        if path in own:
            continue
        target = repo_dir / path
        if not target.is_file():
            missing += 1
        elif filecmp.cmp(source, target, shallow=False):
            same += 1
        else:
            differ += 1
    return TemplateDrift(missing=missing, differ=differ, same=same)


def _synced_files(template_dir: Path, synced_paths: Path) -> dict[str, Path]:
    """The files named by a `.synced-paths.txt`, whose paths are relative to the shipped `src/` folder."""
    shipped: dict[str, Path] = {}
    for entry in template_lists.synced_entries(synced_paths.read_text(encoding="utf-8")):
        source = template_dir / SYNCED_SOURCE / entry
        if source.is_dir():
            shipped.update(_files_under(source, f"{entry.rstrip('/')}/"))
        elif source.is_file():
            shipped[entry] = source
    return shipped


def _core_files(core_dir: Path, path_list: Path) -> dict[str, Path]:
    """The files a `paths.base.txt` ships, whose paths are relative to `_core/` and to a repository's root."""
    return {entry: core_dir / entry for entry in template_lists.base_entries(path_list.read_text(encoding="utf-8"))
            if (core_dir / entry).is_file()}


def _files_under(folder: Path, prefix: str) -> dict[str, Path]:
    """Every file under a folder, keyed by its path below the folder with `prefix` in front."""
    return {f"{prefix}{path.relative_to(folder).as_posix()}": path
            for path in sorted(folder.rglob("*")) if path.is_file()}
