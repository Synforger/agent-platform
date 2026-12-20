"""Check that every test file is tied to a promise in a contract table. Run by `task lint:test-contracts`,
a step of `task ci`.

A repository declares its tables in `.tooling/repo/test-areas.txt`, one area on each line:

  <table> | <the folder the table's paths are written from> | <globs of the test files, separated by spaces>

The table and the globs are written from the repository's root; `.` is the root. A glob is git's `:(glob)`,
so `**` matches any number of folders. A row of a table is

  <guarded thing> | <test file, or `- <why no test can try it>`> | <promise, one sentence>

Blank lines and lines starting with `#` are comments in both files. A guarded thing that has a `/` and no space
is a path, anything else the name of a door or a setting. A `?` before a guarded path (the mark the tables an agent
ships use, for a tool some machines or repositories do not hold) lets the path be missing: the row is still
read, and its test file is still named, but a missing path is not a finding. A row whose test field is a `-`
(the row says it is tried outside this repository) may also name a path that is not here.

Findings (exit 1): a declared table that is not there, a line of another shape, a `-` without a reason, a row
naming a test file or a guarded path that is not there, and a test file of an area on no row of its table.
The rows without a test are counted and listed on every run.

Usage:
  python3 .tooling/local-ci/check_test_contracts.py [--root <repository>]
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

AREAS_FILE = ".tooling/repo/test-areas.txt"
FIELD_COUNT = 3
OPTIONAL_MARK = "?"
# A test field that says no test can try the promise, with the reason.
NO_TEST = re.compile(r"^-\s+(?P<reason>\S.*)$")


class Area(NamedTuple):
    """One line of the declaration."""

    table: str
    base: str
    globs: tuple[str, ...]


class Row(NamedTuple):
    """One row of a table, with its line number."""

    number: int
    guarded: str
    test: str
    promise: str


class Report(NamedTuple):
    """What a check found, and the lines that say what it counted."""

    findings: list[str]
    summary: list[str]


def read_fields(text: str, source: str, shape: str) -> tuple[list[tuple[int, list[str]]], list[str]]:
    """The `|`-separated lines of a file with their numbers, and a finding for each line of another shape."""
    rows = []
    findings = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = [field.strip() for field in line.split("|")]
        if len(fields) != FIELD_COUNT or not all(fields):
            findings.append(f"{source}:{number}: not `{shape}`: {line}")
            continue
        rows.append((number, fields))
    return rows, findings


def read_areas(root: Path) -> tuple[list[Area], list[str]]:
    """The areas the repository declares; none when it has no declaration."""
    declaration = root / AREAS_FILE
    if not declaration.is_file():
        return [], []
    lines, findings = read_fields(declaration.read_text(encoding="utf-8"), AREAS_FILE, "<table> | <base> | <globs>")
    areas: list[Area] = []
    for number, (table, base, globs) in lines:
        if any(area.table == table for area in areas):
            findings.append(f"{AREAS_FILE}:{number}: the table {table} is declared twice")
        elif not (root / base).is_dir():
            findings.append(f"{AREAS_FILE}:{number}: no such folder: {base}")
        else:
            areas.append(Area(table, base, tuple(globs.split())))
    return areas, findings


def list_test_files(root: Path, globs: tuple[str, ...]) -> list[str]:
    """The files git would carry (tracked, or new and not ignored) that match a glob, from the root."""
    command = ["git", "-C", str(root), "ls-files", "-co", "--exclude-standard", "-z", "--",
               *(f":(glob){pattern}" for pattern in globs)]
    listed = subprocess.run(command, check=True, capture_output=True, encoding="utf-8").stdout
    return sorted({path for path in listed.split("\0") if path and (root / path).is_file()})


def check_area(root: Path, area: Area) -> Report:
    """Compare one table with the repository."""
    table = root / area.table
    if not table.is_file():
        return Report([f"{area.table}: declared in {AREAS_FILE}, and not there"], [])
    lines, findings = read_fields(table.read_text(encoding="utf-8"), area.table,
                                  "<guarded thing> | <test file> | <promise>")
    base = root / area.base
    named: set[str] = set()
    untried: list[str] = []
    rows = [Row(number, *fields) for number, fields in lines]
    for row in rows:
        where = f"{area.table}:{row.number}"
        is_optional = row.guarded.startswith(OPTIONAL_MARK)
        guarded = row.guarded.removeprefix(OPTIONAL_MARK)
        is_path = "/" in guarded and not any(char.isspace() for char in guarded)
        if is_path and not is_optional and not row.test.startswith("-") and not (base / guarded).exists():
            findings.append(f"{where}: the guarded path is not there: {guarded}")
        if row.test.startswith("-"):
            without = NO_TEST.match(row.test)
            if without:
                untried.append(f"    {row.guarded}: {without['reason']}")
            else:
                findings.append(f"{where}: a row without a test says why: `- <reason>`")
        elif (base / row.test).is_file():
            named.add(os.path.normpath(base / row.test))
        else:
            findings.append(f"{where}: no such test file: {row.test}")
    present = list_test_files(root, area.globs)
    unnamed = [path for path in present if os.path.normpath(root / path) not in named]
    findings.extend(f"{area.table}: test file on no row: {os.path.relpath(root / path, base)}" for path in unnamed)
    summary = [f"{area.table}: {len(present) - len(unnamed)} of {len(present)} test files named by {len(rows)} rows"]
    if untried:
        summary.append(f"{area.table}: {len(untried)} row(s) without a test:")
        summary.extend(untried)
    return Report(findings, summary)


def check(root: Path) -> Report:
    """Check every declared area."""
    areas, findings = read_areas(root)
    summary: list[str] = []
    for area in areas:
        report = check_area(root, area)
        findings.extend(report.findings)
        summary.extend(report.summary)
    if not areas and not findings:
        summary.append("not checked: no area declared")
    return Report(findings, summary)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    root: Path = parser.parse_args(argv).root.resolve()
    report = check(root)
    for line in report.summary:
        print(line)
    if report.findings:
        for finding in report.findings:
            print(finding, file=sys.stderr)
        print(f"test-contracts: {len(report.findings)} finding(s). Tie each test file to a promise in the table of "
              "its area.", file=sys.stderr)
        return 1
    print("test-contracts: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
