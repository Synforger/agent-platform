#!/usr/bin/env python3
"""List what `audit.sh` has to scan: every dependency list that git tracks in the repository, at any depth.

`audit.sh` calls it once and runs one scanner for each line. It reads only `git ls-files`, so an ignored folder
(`node_modules`, a virtualenv) is never walked, and a dependency list nobody committed is not audited.

One line per target, tab separated: `<kind> <folder from the root, "." for the root> <what to say when nothing runs>`

  uv         a folder with `pyproject.toml` and `uv.lock`            -> pip-audit inside uv's environment
  pip        the root has `pyproject.toml` and no `uv.lock`          -> pip-audit on the active environment
  pnpm       a folder with `package.json` and `pnpm-lock.yaml`       -> pnpm audit
  npm        a folder with `package.json` and `package-lock.json`    -> npm audit (production dependencies)
  unscanned  a dependency list no scanner here reads                 -> not run; the third column says why

A list that is read by no scanner is printed as `unscanned`, never dropped, so the audit says "not looked at"
instead of reporting zero: a folder with `package.json` and no lock, a `yarn.lock` or `bun.lock` folder, a
`pyproject.toml` below the root with no `uv.lock`, and every Swift `Package.resolved`.

Usage:
  python3 audit_targets.py <repository root>
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import PurePosixPath

NODE_LOCKS = {"pnpm-lock.yaml": "pnpm", "package-lock.json": "npm"}
OTHER_NODE_LOCKS = ("yarn.lock", "bun.lock", "bun.lockb")
ROOT_FOLDER = "."
GIT_TIMEOUT_SEC = 60


def tracked_files(root: str) -> list[str]:
    """Every path git tracks in `root`, from the root. Empty when `root` is not a git repository."""
    done = subprocess.run(["git", "-C", root, "ls-files", "-z"], capture_output=True, check=False,
                          timeout=GIT_TIMEOUT_SEC)
    if done.returncode != 0:
        return []
    return [path for path in done.stdout.decode("utf-8", errors="replace").split("\0") if path]


def names_by_folder(paths: list[str]) -> dict[str, set[str]]:
    """The file names that sit in each folder (`.` for the root)."""
    folders: dict[str, set[str]] = {}
    for path in paths:
        parent = PurePosixPath(path).parent.as_posix()
        folders.setdefault(parent, set()).add(PurePosixPath(path).name)
    return folders


def targets(paths: list[str]) -> list[tuple[str, str, str]]:
    """(kind, folder, reason) for every dependency list in `paths`, in folder order."""
    found: list[tuple[str, str, str]] = []
    for folder, names in sorted(names_by_folder(paths).items()):
        if "pyproject.toml" in names:
            if "uv.lock" in names:
                found.append(("uv", folder, ""))
            elif folder == ROOT_FOLDER:
                found.append(("pip", folder, ""))
            else:
                found.append(("unscanned", folder, "pyproject.toml without uv.lock"))
        if "package.json" in names:
            locks = [kind for lock, kind in NODE_LOCKS.items() if lock in names]
            if "pnpm" in locks:
                found.append(("pnpm", folder, ""))
            elif locks:
                found.append((locks[0], folder, ""))
            else:
                other = next((lock for lock in OTHER_NODE_LOCKS if lock in names), None)
                found.append(("unscanned", folder, f"package.json with {other}: no scanner" if other
                              else "package.json without a lock file"))
        if "Package.resolved" in names:
            found.append(("unscanned", folder, "Package.resolved: no scanner for Swift packages"))
    return found


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: audit_targets.py <repository root>", file=sys.stderr)
        return 2
    for kind, folder, reason in targets(tracked_files(argv[0])):
        print(f"{kind}\t{folder}\t{reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
