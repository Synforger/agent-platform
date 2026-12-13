"""Read what a test runner takes from the repository: its declaration, its recorded seconds and its shard.

Called by run_bats.py and run_scripts.py, so a bats file and a shell script are declared `alone`, weighed and split
into shards by the same lines of the same files. Nothing here runs a test.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import select_rules
import shards

SELECT_FILE = ".tooling/repo/test-select.txt"
SECONDS_FILE = ".tooling/repo/test-seconds.txt"
SHARD_VARIABLE = "TEST_SHARD"


def read_declaration(root: Path) -> select_rules.Declaration:
    """What the repository declares of its tests; nothing when it has no declaration."""
    declaration = root / SELECT_FILE
    if not declaration.is_file():
        return select_rules.Declaration()
    return select_rules.parse_declaration(declaration.read_text(encoding="utf-8"), SELECT_FILE)[0]


def repo_path(path: str, root: Path) -> str:
    """The path as the seconds file names it: from the repository's root when it lies inside it."""
    absolute = Path(path).absolute()
    return absolute.relative_to(root.absolute()).as_posix() if absolute.is_relative_to(root.absolute()) else path


def read_seconds(path: Path, source: str) -> dict[str, float]:
    """The seconds a weights file names; none when there is no such file."""
    return shards.parse_seconds(path.read_text(encoding="utf-8"), source) if path.is_file() else {}


def read_shard(argument: str | None) -> shards.Shard | None:
    """The shard the command line names, else the one `$TEST_SHARD` names, or None when neither does."""
    text = argument if argument is not None else os.environ.get(SHARD_VARIABLE, "")
    return shards.parse_shard(text) if text.strip() else None


def take_shard(files: list[str], shard: shards.Shard, root: Path, weight_without_seconds: Callable[[str], float],
               program: str) -> list[str]:
    """The files of one shard, printing the share of the run it holds under the name of the program."""
    seconds = read_seconds(root / SECONDS_FILE, SECONDS_FILE)
    weights = {path: seconds.get(repo_path(path, root), weight_without_seconds(path)) for path in files}
    taken = shards.split(weights, shard.count)[shard.index - 1]
    print(f"{program}: shard={shard.label()} runs {len(taken)} of {len(files)} files, weight "
          f"{sum(weights[path] for path in taken):.1f} of {sum(weights.values()):.1f}", flush=True)
    return taken
