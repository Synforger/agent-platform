"""Write a repository's choices into the shipped ci.yml. Imported by `sync.py`, which writes the result into the
repository, and by `check_drift.py`, which compares the repository's ci.yml with it.

The choices are the lines of `.tooling/repo/repo-choices.yaml` (`ci_runner`, `base_branch`, `ci_shards`,
`ci_push_select`). A GitHub Actions job cannot read a file before it starts, and `runs-on`, the matrix and the
`if` of a job are decided before it does, so the sync writes each value into the line of ci.yml that holds it.
A line that takes a choice ends with a mark, `# choice: <key>`; the mark stays after the value is written, so the
repository's own ci.yml can be written again from its own choices and compared.

This file only reads and writes text: it touches no file and runs no command.
"""

from __future__ import annotations

import re
from typing import Callable, NamedTuple

CI_WORKFLOW = ".github/workflows/ci.yml"
CHOICES_FILE = ".tooling/repo/repo-choices.yaml"


class ChoicesError(Exception):
    """A choice cannot be written; `problems` holds one line for each fault."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


class Choice(NamedTuple):
    """One key of the choices file and the place of its value in ci.yml."""

    key: str
    default: str
    # What follows `<key>:` on its line: the value, optionally quoted, and an optional comment. The pattern of the
    # value is the whole rule of what the key accepts.
    value_pattern: str
    expected: str
    # The value's place in a marked line, written as a regex whose group 1 is the text to replace.
    slot_pattern: str
    # The text that goes into the slot for a value.
    to_slot: Callable[[str], str]


def _shard_list(count: str) -> str:
    """The matrix of the gates for `count` jobs: each value is the TEST_SHARD of one job; one job gets "", which
    leaves it empty so that job runs every selected test and is named `gates`."""
    total = int(count)
    shards = ['""'] if total == 1 else [f'"{shard}/{total}"' for shard in range(1, total + 1)]
    return f"[{','.join(shards)}]"


CHOICES = (
    Choice("ci_runner", "ubuntu-latest", r"[A-Za-z0-9._-]+", "one runner label", r"runs-on: (\S+)", str),
    Choice("base_branch", "develop", r"[^\"'#\s]+", "one branch name", r"'([^']*)' == github\.ref_name", str),
    Choice("ci_shards", "1", r"[1-9]|1[0-9]|20", "a whole number from 1 to 20", r"shard: (\[.*\])",
           _shard_list),
    Choice("ci_push_select", "diff", r"diff|all", "diff or all", r"'([a-z]+)' == '(?:all|diff)'", str),
)
_CHOICE_OF_KEY = {choice.key: choice for choice in CHOICES}
# A mark is `# choice: <key>` at the end of a line, after its value.
_MARKED_LINE = re.compile(r"(?P<head>.*?)(?P<mark>[ \t]+# choice: (?P<key>[a-z_]+))(?P<end>\r?\n?)")


def _read_value(choice: Choice, lines: list[str]) -> tuple[str | None, str | None]:
    """The value of one key and the fault in its lines; the value is None when there is a fault."""
    written = [line for line in lines if line.startswith(f"{choice.key}:")]
    if not written:
        return choice.default, None
    shape = re.compile(rf"{choice.key}:\s*[\"']?({choice.value_pattern})[\"']?\s*(#.*)?")
    found = shape.fullmatch(written[0]) if len(written) == 1 else None
    if found is None:
        return None, f"{CHOICES_FILE}: {choice.key} is not {choice.expected}: {' / '.join(written)}"
    return found.group(1), None


def read_choices(text: str | None) -> dict[str, str]:
    """The value of each key written in the text of the choices file; the default where there is no line.

    `text` is None when the repository has no choices file."""
    lines = (text or "").splitlines()
    values: dict[str, str] = {}
    problems: list[str] = []
    for choice in CHOICES:
        value, problem = _read_value(choice, lines)
        if problem is not None:
            problems.append(problem)
        elif value is not None:
            values[choice.key] = value
    if problems:
        raise ChoicesError(problems)
    return values


def _write_line(line: str, values: dict[str, str]) -> str:
    """The line with the value of its mark written in; a line without a mark at its end is as it was."""
    marked = _MARKED_LINE.fullmatch(line)
    if marked is None:
        return line
    choice = _CHOICE_OF_KEY.get(marked["key"])
    slot = re.search(choice.slot_pattern, marked["head"]) if choice else None
    if choice is None or slot is None:
        raise ChoicesError([f"{CI_WORKFLOW}: no value of `{marked['key']}` to write before its mark: {line.strip()}"])
    head = marked["head"]
    written = f"{head[:slot.start(1)]}{choice.to_slot(values[choice.key])}{head[slot.end(1):]}"
    return f"{written}{marked['mark']}{marked['end']}"


def write_choices(workflow: str, choices_text: str | None) -> str:
    """The text of ci.yml with the repository's choices written into every marked line."""
    values = read_choices(choices_text)
    return "".join(_write_line(line, values) for line in workflow.splitlines(keepends=True))
