"""Name the tests a change needs: the entry of the test selection, run from a repository's root.

  python3 .tooling/runners/select_tests.py [--files | --line]

Prints the one line every reader and the time guard read, then one test file on each line, then the paths no
declaration covers and the notes:

  test-select: kind=<none|part|all> areas=<area names, separated by commas, or -> files=<count>

`all` also when the change cannot be read (the base branch cannot be fetched) and when `TEST_SELECT=all` is set,
which a run of everything sets (the push job of ci.yml when the repository chose `ci_push_select: all`).
`TEST_BASE=<commit>` names the commit a run starts from, and the change is then the paths that differ from that
commit, with no fetch: the push job of ci.yml sets it to the push event's `before` unless the repository chose
`ci_push_select: all`, so every shard job reads the same change. A `TEST_BASE` that is all zeros (a new branch) or
that this clone does not hold reads as a change that cannot be read, so every test runs. `TEST_SELECT=all` wins
over `TEST_BASE`. `--files` prints only the test files, for a stack whose
runner takes a list of files; with no file selected it prints nothing, so guard an empty list before passing it on.
`--line` prints only the one line and does not fetch: it compares with the `origin/<base_branch>` this clone has, and
reads `all` when there is none. It is what `.tooling/repo/test-select-command` runs, for the time guard that wants the
kind of a run before the run, so it answers fast.

The areas are in `.tooling/repo/test-areas.txt`, and what else decides a selection in `.tooling/repo/test-select.txt`
(the format is in select_rules.py). run_bats.py takes this output on its input: `--selection -`.
Exit codes: 0 selected, 2 a declaration this cannot read or no area declared.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import NamedTuple

sys.dont_write_bytecode = True

SELECT_FILE = ".tooling/repo/test-select.txt"
FORCE_VARIABLE = "TEST_SELECT"
FORCE_ALL = "all"
BASE_VARIABLE = "TEST_BASE"
USAGE_EXIT = 2
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local-ci"))
import check_test_contracts  # noqa: E402  (the shipped reader of the areas)
import change_source  # noqa: E402
import select_rules  # noqa: E402


def read_areas(root: Path) -> tuple[tuple[select_rules.AreaTests, ...], list[str]]:
    """The declared areas with their test files, and what is wrong with the declaration."""
    areas, findings = check_test_contracts.read_areas(root)
    tests = tuple(select_rules.AreaTests(area.table, area.base, area.globs,
                                         tuple(check_test_contracts.list_test_files(root, area.globs)))
                  for area in areas)
    return tests, findings


def read_declaration(root: Path) -> tuple[select_rules.Declaration, list[str]]:
    """What `.tooling/repo/test-select.txt` says; nothing declared when the file is not there."""
    declaration = root / SELECT_FILE
    if not declaration.is_file():
        return select_rules.Declaration(), []
    return select_rules.parse_declaration(declaration.read_text(encoding="utf-8"), SELECT_FILE)


class Chosen(NamedTuple):
    """What a run of the selection found: the selection and a reason for each changed path, or what is wrong."""

    selection: select_rules.Selection | None
    reasons: tuple[str, ...]
    findings: tuple[str, ...]


def read_selection(root: Path, *, fetch: bool) -> Chosen:
    """The selection for the change of the repository at `root`, read as the push job of ci.yml reads it.

    `TEST_SELECT=all` selects every test; `TEST_BASE` names the commit the change is read from, with no fetch; else
    the change is read against the base branch, fetched first when `fetch` is set.
    """
    areas, findings = read_areas(root)
    declaration, declaration_findings = read_declaration(root)
    findings += declaration_findings
    if not areas and not findings:
        findings.append(f"{check_test_contracts.AREAS_FILE}: no area declared, so there is no test to select")
    if findings:
        return Chosen(None, (), tuple(findings))

    all_because = None
    changes: tuple[str, ...] = ()
    if os.environ.get(FORCE_VARIABLE) == FORCE_ALL:
        all_because = f"{FORCE_VARIABLE}={FORCE_ALL} is set"
    else:
        read = change_source.read_changes(root, change_source.read_base_branch(root),
                                          fetch=fetch, since=os.environ.get(BASE_VARIABLE) or None)
        all_because, changes = read.unreadable_reason, read.paths
    known_to_run_everything = (check_test_contracts.AREAS_FILE, SELECT_FILE, *(area.name for area in areas))
    selection = select_rules.choose(changes, areas, declaration, everything=known_to_run_everything,
                                    all_because=all_because)
    reasons = select_rules.reason_lines(changes, areas, declaration, everything=known_to_run_everything,
                                        all_because=all_because)
    return Chosen(selection, tuple(reasons), ())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="the repository's root [the current folder]")
    only = parser.add_mutually_exclusive_group()
    only.add_argument("--files", action="store_true", help="print only the selected test files")
    only.add_argument("--line", action="store_true", help="print only the one line, without fetching the base branch")
    arguments = parser.parse_args(argv)
    chosen = read_selection(arguments.root.resolve(), fetch=not arguments.line)
    if chosen.selection is None:
        print("\n".join(chosen.findings), file=sys.stderr)
        return USAGE_EXIT
    if arguments.line:
        lines = [chosen.selection.summary()]
    elif arguments.files:
        lines = list(chosen.selection.files)
    else:
        lines = chosen.selection.report_lines()
    if lines:
        print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
