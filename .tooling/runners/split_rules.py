"""Decide the groups of tests a long bats file runs as, and the `bats --filter` value that picks each group.

Called by run_bats.py, with the file's text and seconds already read: this file touches no file, state or command.
"""

from __future__ import annotations

import math
import re

#: A file whose recorded seconds are over this is split into groups of its tests.
SPLIT_OVER_SECONDS = 30
# The line bats-preprocess takes for a test: the name runs to the last `{` of the line that follows a blank.
TEST_NAME_LINE = re.compile(r"^[ \t]*@test[ \t]+(?P<name>.*[^ \t\n])[ \t]+\{", re.MULTILINE)
QUOTES = ("'", '"')
# What means something in a POSIX extended regex; a backslash before any other character is undefined there.
REGEX_SPECIAL = re.compile(r"[\\^$.|?*+()\[{]")


def read_test_names(text: str) -> list[str]:
    """The names on the `@test` lines of a bats file as `bats --filter` sees them: as written, one outer quote off."""
    names = []
    for found in TEST_NAME_LINE.finditer(text):
        name = found["name"]
        name = name[1:] if name.startswith(QUOTES) else name
        names.append(name[:-1] if name.endswith(QUOTES) else name)
    return names


def split_names(names: list[str], seconds: float, split_over: float) -> list[list[str]]:
    """The groups a file of these tests runs as, from the top in even shares; none when it runs whole.

    A file over the line makes seconds / line groups, rounded up and no more than its tests. A file with two tests of
    one name runs whole, so bats reports the duplicate.
    """
    if split_over <= 0 or seconds <= split_over:
        return []
    group_count = min(math.ceil(seconds / split_over), len(names))
    if group_count < 2 or len(set(names)) != len(names):
        return []
    total = len(names)
    return [names[total * number // group_count:total * (number + 1) // group_count] for number in range(group_count)]


def exact_filter(names: list[str]) -> str:
    """A value of `bats --filter` that matches these names and no other."""
    return "^(" + "|".join(REGEX_SPECIAL.sub(r"\\\g<0>", name) for name in names) + ")$"
