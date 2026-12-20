"""Fail when this repository has drifted from the template files it took. Run by the commit hook and by the
CI workflow directly, and by `task lint:template` (a step of `task ci`) by hand. It reads local files only.

Red when:
  - a file the lock records differs from it or is gone: the work tree against the work tree's lock, and
    the index against the index's lock
  - a shipped file is on neither the lock nor the repository's exclusions
  - the lock is missing
  - an exclusion in `.tooling/repo/template-paths.txt` has no reason
  - the ci.yml of the repository does not hold the values of its `.tooling/repo/repo-choices.yaml` (the choices
    were changed and the sync not run again), or a value there is not one the sync accepts
  - a task of the template no longer runs under its name (an include's `excludes`, a dropped include),
    except the tasks a repository may replace

The index is left out while it carries neither this script nor a lock and `HEAD` has no lock either: a
first sync that is not staged yet.

Usage:
  python3 .tooling/template/check_drift.py [--root <repository>]
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True

import ci_choices  # noqa: E402  (the folder of this script is on the path)
import manifest  # noqa: E402

COMMON_TASKFILE = ".tooling/Taskfile.yml"
SELF = ".tooling/template/check_drift.py"
# The tasks whose content differs from one repository to the next; a repository may exclude and rewrite them.
REPLACEABLE_TASKS = frozenset({"audit", "gen-notices"})


def compare(side: str, lock: manifest.Lock, current: dict[str, manifest.Entry], path_list: manifest.PathList | None,
            exclusions: dict[str, str]) -> list[str]:
    """The findings of one side: `current` holds the files of that side."""
    findings = []
    for path, recorded in sorted(lock.entries.items()):
        if path in exclusions:
            continue
        found = current.get(path)
        if found is None:
            findings.append(f"{path}: removed in the {side}")
        elif found.mode != recorded.mode and found.blob == recorded.blob:
            findings.append(f"{path}: mode {found.mode} in the {side}, the lock records {recorded.mode}")
        elif found != recorded:
            findings.append(f"{path}: changed in the {side}")
    shipped = path_list.shipped if path_list else ()
    findings.extend(f"{path}: shipped by the template and not on the lock of the {side}"
                    for path in shipped if path not in lock.entries and path not in exclusions)
    return findings


def check_declared(side: str, lock_text: str, list_text: str | None, exclusions_text: str | None,
                   current: dict[str, manifest.Entry]) -> list[str]:
    """Read one side's declarations and compare its files with them."""
    try:
        lock = manifest.parse_lock(lock_text)
        path_list = manifest.parse_path_list(list_text) if list_text is not None else None
        exclusions = manifest.parse_repo_exclusions(exclusions_text or "")
    except manifest.DeclarationError as error:
        return [f"{problem} (in the {side})" for problem in error.problems]
    return compare(side, lock, current, path_list, exclusions)


def check_choices(side: str, lock_text: str, exclusions_text: str | None, workflow: str | None,
                  choices: str | None) -> list[str]:
    """The finding of one side when its ci.yml, which the sync writes the repository's choices into, differs from
    the ci.yml written again from the choices file of that side."""
    try:
        lock = manifest.parse_lock(lock_text)
        exclusions = manifest.parse_repo_exclusions(exclusions_text or "")
    except manifest.DeclarationError:
        return []  # reported by check_declared
    if workflow is None or ci_choices.CI_WORKFLOW not in lock.entries or ci_choices.CI_WORKFLOW in exclusions:
        return []
    try:
        written = ci_choices.write_choices(workflow, choices)
    except ci_choices.ChoicesError as error:
        return [f"{problem} (in the {side})" for problem in error.problems]
    if written != workflow:
        fix = "run `task template:sync`" + (" and stage what it wrote" if side == "index" else "")
        return [f"{ci_choices.CI_WORKFLOW}: does not hold the values of {ci_choices.CHOICES_FILE} in the {side}; {fix}"]
    return []


def read_optional(path: Path) -> str | None:
    """The text of a file, or None when there is none."""
    return path.read_text(encoding="utf-8") if path.is_file() else None


def check_work_tree(root: Path) -> list[str]:
    """The findings of the work tree."""
    lock_text = read_optional(root / manifest.LOCK)
    if lock_text is None:
        return [f"{manifest.LOCK}: no lock; run `task template:sync` (it writes the lock)"]
    list_text = read_optional(root / manifest.PATH_LIST)
    exclusions_text = read_optional(root / manifest.REPO_EXCLUSIONS)
    try:
        paths = set(manifest.parse_lock(lock_text).entries)
    except manifest.DeclarationError as error:
        return error.problems
    declared = check_declared("work tree", lock_text, list_text, exclusions_text,
                              manifest.work_tree_entries(root, sorted(paths)))
    written = check_choices("work tree", lock_text, exclusions_text, read_optional(root / ci_choices.CI_WORKFLOW),
                            read_optional(root / ci_choices.CHOICES_FILE))
    return declared + written


def check_index(root: Path) -> list[str]:
    """The findings of the index: what the next commit would hold."""
    entries = manifest.index_entries(root)

    def staged(path: str) -> str | None:
        return manifest.git(root, "cat-file", "blob", entries[path].blob) if path in entries else None

    lock_text = staged(manifest.LOCK)
    if lock_text is None:
        committed = subprocess.run(["git", "-C", str(root), "cat-file", "-e", f"HEAD:{manifest.LOCK}"],
                                   capture_output=True).returncode == 0
        if committed or SELF in entries:
            return [f"{manifest.LOCK}: not in the index, so the commit would hold the template without its lock"]
        return []
    exclusions_text = staged(manifest.REPO_EXCLUSIONS)
    declared = check_declared("index", lock_text, staged(manifest.PATH_LIST), exclusions_text, entries)
    written = check_choices("index", lock_text, exclusions_text, staged(ci_choices.CI_WORKFLOW),
                            staged(ci_choices.CHOICES_FILE))
    return declared + written


def list_tasks(root: Path, taskfile: Path | None = None) -> dict[str, Path]:
    """Each task go-task knows, with the Taskfile that defines it; of the root's Taskfile when none is given."""
    command = ["task", "--list-all", "--json", "--no-status", "--dir", str(root)]
    if taskfile is not None:
        command += ["--taskfile", str(taskfile)]
    output = subprocess.run(command, check=True, capture_output=True, encoding="utf-8").stdout
    return {task["name"]: Path(task["location"]["taskfile"]).resolve() for task in json.loads(output)["tasks"]}


def check_tasks(root: Path) -> list[str]:
    """The template's tasks that no longer come from the template's Taskfile."""
    common = root / COMMON_TASKFILE
    if not common.is_file():
        return []  # a missing file is a finding of the lock, unless the repository declared it its own
    if shutil.which("task") is None:
        return ["go-task is not installed, so an excluded template task cannot be seen "
                "(https://taskfile.dev/installation)"]
    try:
        offered = list_tasks(root, common)
        effective = list_tasks(root)
    except subprocess.CalledProcessError as error:
        return [f"go-task cannot read the Taskfiles: {error.stderr.strip()}"]
    findings = []
    for name in sorted(set(offered) - REPLACEABLE_TASKS):
        if effective.get(name) != common.resolve():
            state = "is replaced by another definition" if name in effective else "is not there"
            findings.append(f"task {name}: the template's task {state}; include {COMMON_TASKFILE} with "
                            f"`flatten: true` and exclude only {', '.join(sorted(REPLACEABLE_TASKS))}")
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    root: Path = parser.parse_args(argv).root.resolve()
    findings = check_work_tree(root) + check_index(root) + check_tasks(root)
    if findings:
        for finding in findings:
            print(finding, file=sys.stderr)
        print(f"template drift: {len(findings)} finding(s). Change a template file in the template repository and "
              f"take it with `task template:sync`, or keep your own with `!<path>  # <reason>` in "
              f"{manifest.REPO_EXCLUSIONS}.", file=sys.stderr)
        return 1
    print("template drift: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
