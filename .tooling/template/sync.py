"""Take the template's files into a repository. Run by `task template:sync` in a derived repository, and by
hand from a clone of the template for a repository's first sync.

In a derived repository, this script only fetches the template (a clone of its `develop`, or the local clone
that TEMPLATE_PATH names) and runs the clone's copy of itself, so the newest sync does the work:

  python3 .tooling/template/sync.py

In a clone of the template:

  python3 _core/.tooling/template/sync.py --into <repository>

The one file that differs between repositories, .github/workflows/ci.yml, is written with the repository's
choices (.tooling/repo/repo-choices.yaml; see ci_choices.py): its lock entry is the file as written, and a choice
that is not accepted stops the sync. Run the sync again after changing the choices file.

Nothing is written when a file the sync would replace or delete was changed in the repository: those files are
named. A file on the lock counts as changed when it differs from both the lock and the template; a file that is
not on the lock, when the template never had that version. TEMPLATE_OVERWRITE=1 replaces the named files.

Environment:
  TEMPLATE_PATH       a local clone of the template to use as it is (no clone is made)
  TEMPLATE_BRANCH     the branch to clone (default: develop)
  TEMPLATE_OVERWRITE  1 replaces the files named as changed in the repository
"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

sys.dont_write_bytecode = True

import ci_choices  # noqa: E402  (the folder of this script is on the path)
import manifest  # noqa: E402

TEMPLATE_URL = "https://github.com/Synforger/personal-template.git"
DEFAULT_BRANCH = "develop"
# The folder of the template's repository that holds what a derived repository gets.
TEMPLATE_FOLDER = "_core"
SELF = ".tooling/template/sync.py"


class Plan(NamedTuple):
    """What a sync would do; paths are written from the repository's root."""

    write: list[str]
    add: list[str]
    remove: list[str]
    local_changes: list[str]
    kept_out: dict[str, str]
    entries: dict[str, manifest.Entry]
    # The text to write in place of the template's file, for a file that takes the repository's choices.
    written: dict[str, str]


class Refusal(Exception):
    """The sync cannot run; the message says why."""


def _read_optional(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.is_file() else None


def template_commit(core: Path) -> str | None:
    """The commit the template's files are at, or None when they are not a commit's (changed, or no git)."""
    try:
        # A copy of the template inside another repository is not that repository's commit.
        if Path(manifest.git(core, "rev-parse", "--show-toplevel").strip()).resolve() != core.parent:
            return None
        if manifest.git(core, "status", "--porcelain", "--", ".").strip():
            return None
        return manifest.git(core, "rev-parse", "HEAD").strip()
    except subprocess.CalledProcessError:
        return None


def history_blobs(core: Path) -> dict[str, set[str]]:
    """Every blob each file of the template ever had. Only trees are read, so a clone without blobs is enough."""
    try:
        log = manifest.git(core, "log", "-m", "--raw", "--no-abbrev", "--no-renames", "--relative", "--format=",
                           "--", ".")
    except subprocess.CalledProcessError:
        return {}
    blobs: dict[str, set[str]] = {}
    for line in log.splitlines():
        if not line.startswith(":"):
            continue
        head, _, path = line.partition("\t")
        fields = head.split()
        blobs.setdefault(path, set()).update(blob for blob in fields[2:4] if blob.strip("0"))
    return blobs


def hash_text(root: Path, text: str) -> str:
    """The blob git would record for `text`."""
    return subprocess.run(["git", "-C", str(root), "hash-object", "--stdin"], input=text.encode("utf-8"),
                          check=True, capture_output=True).stdout.decode("utf-8").strip()


def write_choices(core: Path, target: Path, entries: dict[str, manifest.Entry]) -> dict[str, str]:
    """The template's ci.yml with the repository's choices written in, by path; none when it is not shipped."""
    if ci_choices.CI_WORKFLOW not in entries:
        return {}
    workflow = (core / ci_choices.CI_WORKFLOW).read_bytes().decode("utf-8")
    try:
        text = ci_choices.write_choices(workflow, _read_optional(target / ci_choices.CHOICES_FILE))
    except ci_choices.ChoicesError as error:
        raise Refusal("\n".join(error.problems)) from error
    return {ci_choices.CI_WORKFLOW: text}


def refuse_unsafe_places(target: Path, paths: list[str]) -> None:
    """Refuse a path that is a folder here, or whose folder leads out of the repository through a link."""
    for path in paths:
        destination = target / path
        if destination.is_dir():
            raise Refusal(f"{path} is a folder here and a file in the template")
        if not destination.parent.resolve().is_relative_to(target):
            raise Refusal(f"{path} leads out of the repository through a link")


def decide(core: Path, target: Path) -> Plan:
    """Compare the template at `core` with the repository at `target`."""
    path_list = manifest.parse_path_list((core / manifest.PATH_LIST).read_text(encoding="utf-8"))
    exclusions = manifest.parse_repo_exclusions(_read_optional(target / manifest.REPO_EXCLUSIONS) or "")
    lock_text = _read_optional(target / manifest.LOCK)
    lock = manifest.parse_lock(lock_text) if lock_text is not None else manifest.Lock(None, {})
    shipped = [path for path in path_list.shipped if path not in exclusions]
    new = manifest.work_tree_entries(core, shipped)
    absent = [path for path in shipped if path not in new]
    if absent:
        raise Refusal(f"the template lists files it does not have: {', '.join(absent)}")
    written = write_choices(core, target, new)
    new = {**new, **{path: manifest.Entry(new[path].mode, hash_text(core, text)) for path, text in written.items()}}
    # A file the repository now keeps, or the template now leaves to the repository, stops being the sync's.
    released = {*exclusions, *path_list.excluded, *path_list.add_if_missing}
    held = {path: entry for path, entry in lock.entries.items() if path not in released}
    paths = sorted({*shipped, *held})
    additions = [path for path in path_list.add_if_missing
                 if path not in exclusions and not os.path.lexists(target / path)]
    refuse_unsafe_places(target, paths + additions)
    here = manifest.work_tree_entries(target, paths)
    history: dict[str, set[str]] | None = None
    local_changes = []
    for path in paths:
        mine = here.get(path)
        if mine == new.get(path):
            continue
        if path in held:
            if mine != held[path]:
                local_changes.append(f"{path}: {'removed' if mine is None else 'changed'} here since the last sync")
        elif mine is not None:
            history = history_blobs(core) if history is None else history
            if mine.blob not in history.get(path, set()):
                local_changes.append(f"{path}: holds a version the template never had")
    return Plan(write=[path for path in shipped if here.get(path) != new[path]],
                add=additions,
                remove=[path for path in sorted(held) if path not in new and path in here],
                local_changes=local_changes,
                kept_out={path: reason for path, reason in exclusions.items() if path in path_list.shipped},
                entries=new,
                written=written)


def copy_file(source: Path, destination: Path, text: str | None = None) -> None:
    """Write the template's file, or `text` in its place, with the template's executable bit."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_symlink():
        destination.unlink()
    destination.write_bytes(source.read_bytes() if text is None else text.encode("utf-8"))
    permissions = destination.stat().st_mode
    executable = manifest.work_tree_mode(source) == manifest.EXECUTABLE_MODE
    destination.chmod(permissions | 0o111 if executable else permissions & ~0o111)


def apply(core: Path, target: Path, plan: Plan, commit: str | None) -> None:
    """Write, add and remove the plan's files, then the lock."""
    for path in plan.write + plan.add:
        copy_file(core / path, target / path, plan.written.get(path))
    for path in plan.remove:
        (target / path).unlink()
        folder = (target / path).parent
        while folder != target and not any(folder.iterdir()):
            folder.rmdir()
            folder = folder.parent
    lock = target / manifest.LOCK
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(manifest.format_lock(manifest.Lock(commit, plan.entries)), encoding="utf-8")


def run_checks(target: Path) -> bool:
    """Run the drift check and the docs check of the repository; print the output of a red one."""
    checks = [("lint:template", [sys.executable, "-B", ".tooling/template/check_drift.py"]),
              ("docs:check", ["bash", ".tooling/local-ci/docs-check.sh"])]
    passed = True
    for name, command in checks:
        if not (target / command[-1]).is_file():
            print(f"==> {name}: skipped ({command[-1]} is not there)")
            continue
        done = subprocess.run(command, cwd=target, capture_output=True, encoding="utf-8")
        print(f"==> {name}: {'clean' if done.returncode == 0 else 'RED'}")
        if done.returncode != 0:
            print(done.stdout + done.stderr, end="")
            passed = False
    return passed


def commit_guidance(target: Path, plan: Plan) -> str:
    """The commands that commit exactly what the sync touched, naming each path.

    A path under `tiers/` belongs to the tab of that tier, so it is listed apart and kept out of the commands."""
    removed = [path for path in plan.remove if manifest.git(target, "ls-files", "--", path)]
    paths = [*plan.write, *plan.add, *removed, manifest.LOCK]
    ignored = subprocess.run(["git", "-C", str(target), "check-ignore", "--", *paths],
                             capture_output=True, encoding="utf-8").stdout.split()
    lines = [f"warning: .gitignore ignores {path}; add a `!` line for it" for path in ignored]
    root = [path for path in paths if not path.startswith("tiers/")]
    tiers = [path for path in paths if path.startswith("tiers/")]
    if root:
        named = " \\\n".join(f"      {shlex.quote(path)}" for path in root)
        lines.append("  root files (commit them from this tab):")
        lines.append(f"  git add -- \\\n{named}")
        lines.append(f"  git commit -m 'chore: sync from the template' -- \\\n{named}")
    if tiers:
        lines.append("")
        lines.append("  files under tiers/ (the tab of that tier commits them, not this one):")
        lines.extend(f"    {shlex.quote(path)}" for path in tiers)
    return "\n".join(lines)


def sync(core: Path, target: Path, overwrite: bool) -> int:
    """Take the files of the template at `core` into the repository at `target`."""
    commit = template_commit(core)
    print(f"==> template {core.parent} ({commit[:7] if commit else 'not a clean commit: the lock names none'})",
          flush=True)
    plan = decide(core, target)
    if plan.kept_out:
        print("==> kept out of this repository (the template ships them):")
        for path, reason in sorted(plan.kept_out.items()):
            print(f"    {path}  # {reason}")
    if plan.local_changes:
        report = "".join(f"    {change}\n" for change in plan.local_changes)
        if not overwrite:
            print(f"error: files changed in this repository — nothing was synced:\n{report}"
                  "  For each: send the change to the template repository, keep your own with\n"
                  f"  `!<path>  # <reason>` in {manifest.REPO_EXCLUSIONS}, or drop it and sync again with\n"
                  "  TEMPLATE_OVERWRITE=1.", file=sys.stderr)
            return 1
        print(f"==> TEMPLATE_OVERWRITE=1: replacing\n{report}", end="")
    lock_before = _read_optional(target / manifest.LOCK)
    apply(core, target, plan, commit)
    for verb, paths in (("written", plan.write), ("added", plan.add), ("removed", plan.remove)):
        for path in paths:
            print(f"    {verb:8} {path}")
    if not run_checks(target):
        print("error: the files are synced but a check is red. Fix it, then commit.", file=sys.stderr)
        return 1
    unchanged = not (plan.write or plan.add or plan.remove) and lock_before == _read_optional(target / manifest.LOCK)
    if unchanged:
        print("==> already up to date")
        return 0
    print("==> synced. Review with `git diff`, then commit what the sync touched:")
    print(commit_guidance(target, plan))
    return 0


def fetch_and_sync(target: Path) -> int:
    """Get the template and hand over to the sync it carries."""
    with tempfile.TemporaryDirectory(prefix="template-sync-") as folder:
        local = os.environ.get("TEMPLATE_PATH")
        if local:
            template = Path(local).expanduser().resolve()
        else:
            template = Path(folder) / "template"
            branch = os.environ.get("TEMPLATE_BRANCH") or DEFAULT_BRANCH
            print(f"==> cloning {TEMPLATE_URL} ({branch})", flush=True)
            subprocess.run(["git", "clone", "--quiet", "--filter=blob:none", f"--branch={branch}", TEMPLATE_URL,
                            str(template)], check=True)
        script = template / TEMPLATE_FOLDER / SELF
        if not script.is_file():
            raise Refusal(f"{script} is not there: not a clone of the template")
        return subprocess.run([sys.executable, "-B", str(script), "--into", str(target)]).returncode


def check_target(core: Path, target: Path) -> None:
    """Refuse a target that is not the root of a git repository, or is the template itself."""
    done = subprocess.run(["git", "-C", str(target), "rev-parse", "--show-toplevel"],
                          capture_output=True, encoding="utf-8")
    if done.returncode != 0 or Path(done.stdout.strip()).resolve() != target:
        raise Refusal(f"{target} is not the root of a git repository")
    if target == core.parent or (target / TEMPLATE_FOLDER / manifest.PATH_LIST).is_file():
        raise Refusal(f"{target} is the template itself")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--into", type=Path, help="the repository to sync, when run from a clone of the template")
    arguments = parser.parse_args(argv)
    # The folder that holds `.tooling/`: the template's `_core/`, or a derived repository's root.
    base = Path(__file__).resolve().parents[2]
    try:
        if arguments.into is None:
            if base.name == TEMPLATE_FOLDER:
                raise Refusal("this is the template; name the repository with --into <repository>")
            return fetch_and_sync(base)
        if base.name != TEMPLATE_FOLDER:
            raise Refusal(f"--into runs from a clone of the template ({TEMPLATE_FOLDER}/{SELF})")
        target = arguments.into.resolve()
        check_target(base, target)
        return sync(base, target, overwrite=os.environ.get("TEMPLATE_OVERWRITE") == "1")
    except (Refusal, manifest.DeclarationError) as error:
        print(f"error: {error}\nnothing was synced", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        print(f"error: {' '.join(map(str, error.cmd))} failed (exit {error.returncode})\n{error.stderr or ''}",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
