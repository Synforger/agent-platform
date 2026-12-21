"""Run the tests a change needs, and say for each changed path which tests it hit.

  python3 .tooling/runners/run_selected.py [--no-fetch] [--dry-run] [--label <name>]

It reads the change as select_tests.py reads it, so a tab, a child and the push job of ci.yml (`ci_push_select: diff`)
select the same tests: the work tree against the merge-base with `origin/<base_branch>` (fetched first unless
`--no-fetch`), `TEST_BASE=<commit>` for the change since a commit, `TEST_SELECT=all` for every test. It prints the
selection's line, then one line for each changed path:

  test-select: kind=part areas=app/contracts.txt files=2
  app/main.py -> app/tests/a.bats app/tests/b.bats
  README.md -> no test (a document)

For a selection of some tests it then runs the command of `.tooling/repo/test-run-command` (one line; for bats
repositories `python3 .tooling/runners/run_bats.py --limit <seconds> --selection -`) with the selection, in the form
select_tests.py prints it, on its standard input, behind heavy_run.py (label `test:changed` or `--label`), so the run
waits for room in the machine's memory. `--dry-run` stops after the lines of reasons. When the command is the bats
runner and no selected test is a `.bats` file (the shipped line in a repository whose tests are pytest or plain
scripts), it stops before the run and says to write the repository's own command there.

The tests of a part of the repository are this command's whole range. A change that selects every test (a shared
fixture, a path nothing declares, a base branch that cannot be read) is not run here: the full run is the
repository's own to start, when there is a reason for it.
Exit codes: the test command's (0 green, 1 red); 0 when no test is needed; 2 a declaration or `test-run-command` this
cannot use; 3 the selection is every test, so nothing ran.
"""

from __future__ import annotations

import argparse
import shlex
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True

import select_rules  # noqa: E402
import select_tests  # noqa: E402

RUN_COMMAND_FILE = ".tooling/repo/test-run-command"
GATE = Path(__file__).resolve().with_name("heavy_run.py")
DEFAULT_LABEL = "test:changed"
# The selection goes to the command on its standard input, which another machine cannot be sent, so it runs here.
LOCAL = "local"
EXIT_USAGE = 2
EXIT_EVERYTHING = 3
BATS_RUNNER = "run_bats.py"
BATS_SUFFIX = ".bats"
# A command for tests that are not bats, said when the bats runner meets them: it keeps the selection's lines that
# are test files and hands them to pytest.
OWN_COMMAND_EXAMPLE = """sh -c 'grep -E "\\.py$" | xargs python3 -m pytest -q'"""


def read_run_command(root: Path) -> tuple[list[str], str | None]:
    """The words of the command in `test-run-command`, and what is wrong when it is missing or empty."""
    path = root / RUN_COMMAND_FILE
    try:
        words = shlex.split(path.read_text(encoding="utf-8"))
    except OSError:
        return [], f"{RUN_COMMAND_FILE}: not there, so there is no command to run the selected tests with"
    except ValueError as error:
        return [], f"{RUN_COMMAND_FILE}: {error}"
    return (words, None) if words else ([], f"{RUN_COMMAND_FILE}: empty")


def bats_runner_without_bats(command: list[str], files: tuple[str, ...]) -> str | None:
    """What is wrong when the command is the bats runner and none of the selected tests is a bats file."""
    if not any(Path(word).name == BATS_RUNNER for word in command) or any(f.endswith(BATS_SUFFIX) for f in files):
        return None
    return (f"{RUN_COMMAND_FILE}: runs the bats runner, but none of the {len(files)} selected tests is a "
            f"{BATS_SUFFIX} file (first: {files[0]}). Write this repository's own command there: it gets the "
            f"selection on its standard input, one test file on a line; for pytest, for example: {OWN_COMMAND_EXAMPLE}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="the repository's root [the current folder]")
    parser.add_argument("--no-fetch", action="store_true", help="compare with the base ref held here, no fetch")
    parser.add_argument("--dry-run", action="store_true", help="print the selection and its reasons, and run no test")
    parser.add_argument("--label", default=DEFAULT_LABEL, help="the heavy run's name in the claim [%(default)s]")
    arguments = parser.parse_args(argv)
    root: Path = arguments.root.resolve()

    chosen = select_tests.read_selection(root, fetch=not arguments.no_fetch)
    if chosen.selection is None:
        print("\n".join(chosen.findings), file=sys.stderr)
        return EXIT_USAGE
    selection = chosen.selection
    print("\n".join([selection.summary(), *chosen.reasons]))
    if selection.kind == select_rules.KIND_ALL:
        print("run_selected: every test is needed, which this command does not run; start the repository's "
              "full test run when there is a reason for it")
        return EXIT_EVERYTHING
    if selection.kind == select_rules.KIND_NONE or arguments.dry_run:
        return 0
    command, problem = read_run_command(root)
    problem = problem or bats_runner_without_bats(command, selection.files)
    if problem:
        print(problem, file=sys.stderr)
        return EXIT_USAGE
    gated = [sys.executable, str(GATE), "--label", arguments.label, "--where", LOCAL, "--", *command]
    print(f"run_selected: {shlex.join(command)}", flush=True)
    return subprocess.run(gated, input="\n".join(selection.report_lines()) + "\n", text=True, cwd=root,
                          check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
