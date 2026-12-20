"""Decide which tests a change needs, from the changed paths and the repository's declarations.

Nothing here touches a file, git or a process, so a test calls `choose` directly. Used by select_tests.py (which reads
the repository and prints the report this module writes) and by run_bats.py (which reads that report and the
declaration of the tests that run alone or unsplit).

An area is one line of `.tooling/repo/test-areas.txt`; its name is the path of its table. The declaration of what
else decides a selection is `.tooling/repo/test-select.txt`, one line each:

  <what> | <globs, separated by spaces>

  all             a change here runs every test: the shared fixtures, the runner, the Taskfile, the lock files
  docs            a change here needs no test
  alone           the test file cannot run beside another: it runs by itself after the others
  whole           the tests of the file share state: run_bats.py runs the file as one, never split into groups
  input <table>   a change here also runs the area whose table is <table>

The globs are written from the repository's root; `**` matches any number of folders, `*` stays inside one.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, replace
from typing import NamedTuple

KIND_NONE = "none"
KIND_PART = "part"
KIND_ALL = "all"
SUMMARY_PREFIX = "test-select: "
UNDECLARED_PREFIX = "undeclared: "
NOTE_PREFIX = "note: "
NOT_SELECTED_PREFIX = "not-selected: "
NO_AREAS = "-"
FIELD_COUNT = 2
# A selection names this many of the paths that run everything; the rest is a count.
NOTE_PATH_COUNT = 5
INPUT_WORD = "input"
DECLARATION_WORDS = ("all", "docs", "alone", "whole")
OUTCOME_EVERYTHING = "everything"
OUTCOME_AREAS = "areas"
OUTCOME_DOCS = "docs"
OUTCOME_UNDECLARED = "undeclared"
SUMMARY_LINE = re.compile(
    rf"^{re.escape(SUMMARY_PREFIX)}kind=(?P<kind>none|part|all) areas=(?P<areas>\S+) files=(?P<files>\d+)$")


class Declaration(NamedTuple):
    """What `.tooling/repo/test-select.txt` says."""

    everything: tuple[str, ...] = ()
    docs: tuple[str, ...] = ()
    alone: tuple[str, ...] = ()
    whole: tuple[str, ...] = ()
    inputs: tuple[tuple[str, tuple[str, ...]], ...] = ()


class AreaTests(NamedTuple):
    """One area as the selection sees it: its table's path, its base folder, its test globs and its test files."""

    name: str
    base: str
    globs: tuple[str, ...]
    files: tuple[str, ...]


class PathDecision(NamedTuple):
    """What a change of one path runs: every test, the tests of some areas, or no test (`outcome` says which)."""

    path: str
    outcome: str
    areas: tuple[AreaTests, ...] = ()


@dataclass(frozen=True)
class Selection:
    """What a change needs: the kind, the areas chosen, the test files, and what to say beside them."""

    kind: str
    area_names: tuple[str, ...]
    files: tuple[str, ...]
    not_selected_count: int = 0
    undeclared: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    def summary(self) -> str:
        """The one line a reader and the time guard read."""
        areas = ",".join(self.area_names) if self.area_names else NO_AREAS
        return f"{SUMMARY_PREFIX}kind={self.kind} areas={areas} files={len(self.files)}"

    def detail_lines(self) -> list[str]:
        """The paths nothing declares and the notes, one on each line."""
        return [*(f"{UNDECLARED_PREFIX}{path}" for path in self.undeclared),
                *(f"{NOTE_PREFIX}{note}" for note in self.notes)]

    def report_lines(self) -> list[str]:
        """The summary, one test file on each line, the details, and the count of the files not selected."""
        return [self.summary(), *self.files, *self.detail_lines(), f"{NOT_SELECTED_PREFIX}{self.not_selected_count}"]


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Git's `:(glob)` pathspec as a regex: `**/` is any folders (or none), `**` anything, `*` inside one folder."""
    parts: list[str] = []
    position = 0
    while position < len(pattern):
        if pattern.startswith("**/", position):
            parts.append("(?:.*/)?")
            position += 3
        elif pattern.startswith("**", position):
            parts.append(".*")
            position += 2
        elif pattern[position] == "*":
            parts.append("[^/]*")
            position += 1
        elif pattern[position] == "?":
            parts.append("[^/]")
            position += 1
        else:
            parts.append(re.escape(pattern[position]))
            position += 1
    return re.compile("".join(parts) + r"\Z")


def matches_any(path: str, patterns: tuple[str, ...]) -> bool:
    """Whether the path matches one of the globs."""
    return any(glob_to_regex(pattern).match(path) for pattern in patterns)


def parse_declaration(text: str, source: str) -> tuple[Declaration, list[str]]:
    """The declaration, and a finding for each line of another shape."""
    words: dict[str, list[str]] = {word: [] for word in DECLARATION_WORDS}
    inputs: dict[str, list[str]] = {}
    findings: list[str] = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = [part.strip() for part in line.split("|")]
        if len(fields) != FIELD_COUNT or not all(fields):
            findings.append(f"{source}:{number}: not `<what> | <globs>`: {line}")
            continue
        what, globs = fields[0].split(), fields[1].split()
        if len(what) == 1 and what[0] in DECLARATION_WORDS:
            words[what[0]].extend(globs)
        elif len(what) == 2 and what[0] == INPUT_WORD:
            inputs.setdefault(what[1], []).extend(globs)
        else:
            findings.append(f"{source}:{number}: <what> is {', '.join(DECLARATION_WORDS)} or `{INPUT_WORD} <table>`: "
                            f"{fields[0]}")
    declaration = Declaration(tuple(words["all"]), tuple(words["docs"]), tuple(words["alone"]),
                              tuple(words["whole"]), tuple((table, tuple(globs)) for table, globs in inputs.items()))
    return declaration, findings


ROOT_BASE = "."


def is_under(path: str, base: str) -> bool:
    """Whether the path is in the folder `base`, a folder of its own (the root `.` is not one)."""
    folder = posixpath.normpath(base)
    return folder != ROOT_BASE and (path == folder or path.startswith(folder + "/"))


def areas_of_path(path: str, areas: tuple[AreaTests, ...], declaration: Declaration) -> list[AreaTests]:
    """The areas a change of this path runs: those whose test globs, base folder or declared inputs it falls in.
    An area written from the root (`.`) has no folder of its own that the path could fall in, so the root holds
    it by its test globs and inputs alone; otherwise one area written from the root would run on every change."""
    inputs = dict(declaration.inputs)
    return [area for area in areas
            if matches_any(path, area.globs) or is_under(path, area.base)
            or matches_any(path, inputs.get(area.name, ()))]


def decide_path(path: str, areas: tuple[AreaTests, ...], declaration: Declaration,
                everything: tuple[str, ...] = ()) -> PathDecision:
    """What a change of this path runs, in the order `choose` documents."""
    if matches_any(path, declaration.everything) or path in everything:
        return PathDecision(path, OUTCOME_EVERYTHING)
    found = tuple(areas_of_path(path, areas, declaration))
    if found:
        return PathDecision(path, OUTCOME_AREAS, found)
    if matches_any(path, declaration.docs):
        return PathDecision(path, OUTCOME_DOCS)
    return PathDecision(path, OUTCOME_UNDECLARED)


def choose(changes: tuple[str, ...], areas: tuple[AreaTests, ...], declaration: Declaration, *,
           everything: tuple[str, ...] = (), all_because: str | None = None) -> Selection:
    """The selection for the changed paths.

    Each path is decided by `decide_path`: a path declared `all` (or in `everything`, the paths the machine knows
    run every test) runs everything; then the areas whose test globs, base folder or inputs it falls in; then a
    path declared `docs` needs nothing; any other path runs everything and is named. `all_because` runs everything
    for a reason found before the paths are read. When every area is chosen, the kind is `all`.
    """
    all_files = tuple(sorted({path for area in areas for path in area.files}))
    everything_selection = Selection(KIND_ALL, tuple(area.name for area in areas), all_files)
    if all_because is not None:
        return replace(everything_selection, notes=(all_because,))
    chosen: dict[str, AreaTests] = {}
    declared_all: list[str] = []
    undeclared: list[str] = []
    for decision in (decide_path(path, areas, declaration, everything) for path in changes):
        if decision.outcome == OUTCOME_EVERYTHING:
            declared_all.append(decision.path)
        elif decision.outcome == OUTCOME_UNDECLARED:
            undeclared.append(decision.path)
        else:
            chosen.update({area.name: area for area in decision.areas})
    notes: tuple[str, ...] = ()
    if declared_all:
        shown = ", ".join(declared_all[:NOTE_PATH_COUNT])
        more = f" and {len(declared_all) - NOTE_PATH_COUNT} more" if len(declared_all) > NOTE_PATH_COUNT else ""
        notes = (f"declared to run every test: {shown}{more}",)
    if declared_all or undeclared or len(chosen) == len(areas):
        return replace(everything_selection, undeclared=tuple(undeclared), notes=notes)
    files = tuple(sorted({path for area in chosen.values() for path in area.files}))
    return Selection(KIND_PART if chosen else KIND_NONE, tuple(chosen), files, len(all_files) - len(files))


def reason_lines(changes: tuple[str, ...], areas: tuple[AreaTests, ...], declaration: Declaration, *,
                 everything: tuple[str, ...] = (), all_because: str | None = None) -> list[str]:
    """Why the selection is what it is: one line `<path> -> <what it runs>` for each changed path, decided as `choose`
    decides it; with `all_because` the one line of that reason. A change of no path has no line."""
    if all_because is not None:
        return [f"every test: {all_because}"]
    return [f"{decision.path} -> {_describe(decision)}"
            for decision in (decide_path(path, areas, declaration, everything) for path in changes)]


def _describe(decision: PathDecision) -> str:
    """What a decision runs, in words: the test files of its areas (the first few), or why every test or none."""
    if decision.outcome == OUTCOME_EVERYTHING:
        return "every test (declared to run every test)"
    if decision.outcome == OUTCOME_UNDECLARED:
        return "every test (no area and no declaration holds this path)"
    if decision.outcome == OUTCOME_DOCS:
        return "no test (a document)"
    files = sorted({path for area in decision.areas for path in area.files})
    if not files:
        return f"no test file (area {', '.join(area.name for area in decision.areas)} holds none)"
    more = f" and {len(files) - NOTE_PATH_COUNT} more" if len(files) > NOTE_PATH_COUNT else ""
    return " ".join(files[:NOTE_PATH_COUNT]) + more


def parse_report(text: str) -> Selection | None:
    """Read back what `Selection.report_lines` wrote; None when the text has no summary line."""
    summary = None
    files: list[str] = []
    undeclared: list[str] = []
    notes: list[str] = []
    not_selected_count = 0
    for line in text.splitlines():
        found = SUMMARY_LINE.match(line)
        if found:
            summary = found
        elif line.startswith(UNDECLARED_PREFIX):
            undeclared.append(line[len(UNDECLARED_PREFIX):])
        elif line.startswith(NOTE_PREFIX):
            notes.append(line[len(NOTE_PREFIX):])
        elif line.startswith(NOT_SELECTED_PREFIX):
            not_selected_count = int(line[len(NOT_SELECTED_PREFIX):])
        elif line.strip():
            files.append(line.strip())
    if summary is None:
        return None
    names = () if summary["areas"] == NO_AREAS else tuple(summary["areas"].split(","))
    return Selection(summary["kind"], names, tuple(files), not_selected_count, tuple(undeclared), tuple(notes))
