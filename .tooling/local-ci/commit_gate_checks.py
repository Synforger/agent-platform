"""Run the light first steps of `task ci` from the commit hook, so a commit that would turn them red is stopped
on the machine and not after the push. Called by `.githooks/pre-commit` (step 4).

The steps are the commands of `task lint:test-contracts`, `task docs:check` and `task lint:versions`, run from the
repository's root in that order. A step whose file the repository does not have is skipped (the template's own
repository and an older derived one have none of them). Every step runs, so one commit shows all of the red at once.

Exit 0 when every step that ran passed; exit 1 and a line naming the failed steps otherwise.

Usage:
  python3 .tooling/local-ci/commit_gate_checks.py [--root <repository>]
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True

# (task name, interpreter, file from the root): the same commands as the `cmds` of the task in .tooling/Taskfile.yml.
STEPS = (
    ("lint:test-contracts", "python3", ".tooling/local-ci/check_test_contracts.py"),
    ("docs:check", "bash", ".tooling/local-ci/docs-check.sh"),
    ("lint:versions", "bash", ".tooling/local-ci/lint-versions.sh"),
)


def run_steps(root: Path) -> list[str]:
    """Run the steps whose file exists; return the names of the ones that failed."""
    failed = []
    for task, interpreter, script in STEPS:
        if not (root / script).is_file():
            continue
        started = time.monotonic()
        result = subprocess.run([interpreter, script], cwd=root, check=False)
        seconds = time.monotonic() - started
        print(f"commit gate: {task} {'passed' if result.returncode == 0 else 'FAILED'} ({seconds:.1f} s)")
        if result.returncode != 0:
            failed.append(task)
    return failed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args()
    failed = run_steps(args.root.resolve())
    if failed:
        names = ", ".join(f"`task {task}`" for task in failed)
        print(f"commit gate: refused. Run {names} (or `task ci`) to see the same check.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
