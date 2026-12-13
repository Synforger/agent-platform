"""Run bats files in parallel, each under a time limit per test, and name the slowest 10 tests.

Called by a Taskfile task and by CI. The files are named on the command line, or taken from what select_tests.py
printed:

  python3 .tooling/runners/run_bats.py --limit <seconds> [--jobs N] [bats flags] <files or folders>
  python3 .tooling/runners/select_tests.py | python3 .tooling/runners/run_bats.py --limit <seconds> --selection -
  TEST_SHARD=2/3 python3 .tooling/runners/run_bats.py --limit <seconds> ...      (or --shard 2/3)
  python3 .tooling/runners/run_bats.py --limit <seconds> --write-seconds .tooling/repo/test-seconds.txt tests/

The limit is the repository's value. Flags of bats that take no value (such as `--no-tempdir-cleanup`) go to every
bats process. Each file runs in its own bats process, `--jobs` of them at a time; the files `alone` in
`.tooling/repo/test-select.txt` run one by one after the others.
A file whose seconds in `.tooling/repo/test-seconds.txt` are over `--split-over` (30, 0 splits none) runs as several
groups of its tests, seconds / line of them rounded up and no more than its tests: the `@test` lines from the top in
even shares, each group a bats process of its own (`--filter` with the exact names) beside the other files. A file does
not split when it is `alone` or `whole` in test-select.txt, when no line records its seconds, or when its `@test` lines
do not name the tests bats counts in it one to one. The file is red when any group is, and its seconds are their sum.
Without `--jobs` the count is the number of CPUs, unless `$AGENT_PLATFORM_ROOT` names a platform folder on the
machine: then the count is 1 while its load line (`state/platform/load-line.json`) is `narrow` or `stop`, and else
what the CPUs leave after the counts the other running runners claim in `state/platform/heavy-claims/`, never below 1.
With the variable set a run claims its count there, also with `--jobs`, and removes the claim when it ends.
The selection's line is printed with the count: `test-select: ... files=<n> parallel=<count>`.
A test that ran past the limit while the machine was busy runs again: by itself in a split file, its whole file in a
file that ran whole or where its name cannot pick it; only a test that runs past the limit again is red.
Every run prints the kind of the selection, the files run and not run, the seconds and the slowest tests (in pytest's
`--durations` form).
With a shard `k/N` the files (after the selection) are split into N shards of about the same weight, and only the k-th
runs: a CI job each. A file weighs its seconds in `.tooling/repo/test-seconds.txt`, or the count of its tests when that
file does not name it (shards.py). `--write-seconds <file>` writes each file's seconds of the run into that file, beside
the lines of the files that did not run; a repository runs it on its own machine and commits the file, or writes it
from the headers of a CI run's files with ci_seconds.py.
Exit codes: 0 green, 1 red, 2 a command line, selection, shard or seconds file this cannot use, 69 `bats` or
`timeout` (`gtimeout` on a Mac) is not installed.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.dont_write_bytecode = True

import bats_file  # noqa: E402
import heavy_claim  # noqa: E402
import load_line  # noqa: E402
import parallel_rules  # noqa: E402
import select_rules  # noqa: E402
import shards  # noqa: E402
import split_rules  # noqa: E402

SELECT_FILE = ".tooling/repo/test-select.txt"
SECONDS_FILE = ".tooling/repo/test-seconds.txt"
SHARD_VARIABLE = "TEST_SHARD"
PLATFORM_VARIABLE = "AGENT_PLATFORM_ROOT"
CLAIMS_FOLDER = Path("state/platform/heavy-claims")
PARALLEL_FIELD = "parallel="
TEST_LINE = re.compile(r"^\s*@test\b", re.MULTILINE)
SLOWEST_COUNT = 10
EXIT_RED = 1
EXIT_USAGE = 2
EXIT_ENVIRONMENT = 69
TIMEOUT_PROGRAMS = ("timeout", "gtimeout")


def missing_program() -> str | None:
    """What this runner needs and the machine lacks, as one line, or None."""
    if shutil.which("bats") is None:
        return "bats is not installed (brew install bats-core)"
    if not any(shutil.which(program) for program in TIMEOUT_PROGRAMS):
        return "timeout is not installed, so bats cannot stop a test at the limit (brew install coreutils)"
    return None


@contextlib.contextmanager
def held_parallel(requested_jobs: int | None) -> Iterator[int]:
    """The files to run at a time, claimed on the machine's platform folder while the run lasts when there is one."""
    cores = os.cpu_count() or 1
    platform = os.environ.get(PLATFORM_VARIABLE, "")
    if not platform:
        yield requested_jobs or cores
        return
    platform_root = Path(platform)
    if requested_jobs:
        def choose(claimed_by_others: int) -> int:
            return requested_jobs
    else:
        line_state = load_line.read_line_state(platform_root)

        def choose(claimed_by_others: int) -> int:
            return parallel_rules.choose_parallel(cores, cores, line_state, claimed_by_others)
    with heavy_claim.HeavyClaim(platform_root / CLAIMS_FOLDER, choose) as claim:
        yield claim.parallel


def expand(paths: list[str]) -> list[str]:
    """The bats files named, a folder standing for the files under it."""
    files: list[str] = []
    for path in paths:
        folder = Path(path)
        files += sorted(str(found) for found in folder.rglob("*.bats")) if folder.is_dir() else [path]
    return files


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


def count_tests(path: str) -> int:
    """The count of the `@test` lines of a bats file, 0 when it cannot be read."""
    try:
        return len(TEST_LINE.findall(Path(path).read_text(encoding="utf-8", errors="replace")))
    except OSError:
        return 0


def take_shard(files: list[str], shard: shards.Shard, root: Path) -> list[str]:
    """The files of one shard, printing the share of the run it holds."""
    seconds = read_seconds(root / SECONDS_FILE, SECONDS_FILE)
    weights = {path: seconds.get(repo_path(path, root), float(count_tests(path))) for path in files}
    taken = shards.split(weights, shard.count)[shard.index - 1]
    print(f"bats: shard={shard.label()} runs {len(taken)} of {len(files)} files, weight "
          f"{sum(weights[path] for path in taken):.1f} of {sum(weights.values()):.1f}", flush=True)
    return taken


def write_seconds(target: Path, previous: dict[str, float], results: list[bats_file.FileResult], root: Path) -> None:
    """Write each file's seconds of this run over the previous lines, dropping lines of files no longer there."""
    current = {repo_path(result.path, root): result.seconds for result in results}
    seconds = shards.merge_seconds(previous, current, lambda path: (root / path).is_file())
    target.write_text(shards.format_seconds(seconds), encoding="utf-8")
    print(f"bats: wrote the seconds of {len(results)} files to {target}")


def read_test_names(path: str) -> list[str]:
    """The test names of a bats file, none when it cannot be read."""
    try:
        return split_rules.read_test_names(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return []


def count_bats_tests(path: str, environment: dict[str, str], bats_options: list[str]) -> int | None:
    """The count of tests bats finds in a file, or None when bats cannot say."""
    completed = subprocess.run(["bats", "--count", *bats_options, path], env=environment, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, check=False)
    counted = completed.stdout.strip()
    return int(counted) if completed.returncode == 0 and counted.isdigit() else None


def split_file(path: str, seconds: float, split_over: float, environment: dict[str, str],
               bats_options: list[str]) -> list[list[str]]:
    """The groups of test names a long file runs as, or none when it runs whole."""
    groups = split_rules.split_names(read_test_names(path), seconds, split_over)
    # A test the lines do not name (one a helper registers) would be in no group and so never run.
    if groups and count_bats_tests(path, environment, bats_options) != sum(map(len, groups)):
        return []
    return groups


def run_tests(path: str, names: list[str], environment: dict[str, str],
              bats_options: list[str]) -> bats_file.FileResult:
    """Run the named tests of a file in a bats process of their own, or the whole file when none is named."""
    chosen = ["--filter", split_rules.exact_filter(names)] if names else []
    return bats_file.run_file(path, environment, [*bats_options, *chosen])


def join_results(path: str, parts: list[tuple[str, bats_file.FileResult]]) -> bats_file.FileResult:
    """Several runs of one file, each with its title, as the file's one result."""
    results = [result for _, result in parts]
    return bats_file.FileResult(
        path, next((result.exit_code for result in results if result.exit_code != 0), 0),
        "".join(f"----- {title} ({result.seconds:.1f}s) -----\n{result.output}" for title, result in parts),
        tuple(case for result in results for case in result.tests), sum(result.seconds for result in results))


def print_file(result: bats_file.FileResult, *, is_again: bool = False) -> None:
    """Print one file's whole output under its header, so files that ran beside each other do not interleave."""
    print(f"{shards.file_header(result.path, result.seconds, is_again=is_again)}\n{result.output}", end="",
          flush=True)


def run_beside(files: list[str], groups: list[list[list[str]]], jobs: int, environment: dict[str, str],
               bats_options: list[str]) -> list[list[bats_file.FileResult]]:
    """Run the files, a split one as its groups, `jobs` processes at a time, and print each file when it is done.

    Returns the results of each file's processes. A split file has none when a group of it ran another count of tests
    than it names and none of them failed: its groups cannot be trusted to hold every test.
    """
    parts: list[dict[int, bats_file.FileResult]] = [{} for _ in files]
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        submitted = {pool.submit(run_tests, path, names, environment, bats_options): (position, number)
                     for position, path in enumerate(files)
                     for number, names in enumerate(groups[position] or [[]])}
        for future in as_completed(submitted):
            position, number = submitted[future]
            parts[position][number] = future.result()
            group_count = len(groups[position])
            if len(parts[position]) < max(group_count, 1):
                continue
            path = files[position]
            ordered = [parts[position][index] for index in range(len(parts[position]))]
            if not group_count:
                print_file(ordered[0])
            elif any(len(part.tests) != len(names) and not part.failed_tests()
                     for part, names in zip(ordered, groups[position], strict=True)):
                print(f"===== {path}: its groups did not run the tests they name; the whole file runs =====",
                      flush=True)
                parts[position] = {}
            else:
                titles = [f"{path} [{index}/{group_count}]" for index in range(1, group_count + 1)]
                print_file(join_results(path, list(zip(titles, ordered, strict=True))))
    return [[done[index] for index in range(len(done))] for done in parts]


def run_again(result: bats_file.FileResult, names: list[str], environment: dict[str, str],
              bats_options: list[str]) -> bats_file.FileResult:
    """Run again what ran past the limit in a file, and give the file's result with the new runs.

    `names` are the names a split file's tests were picked by, in the order of the results, and each test past the
    limit runs by itself. The whole file runs again instead when they are not one for each result (a file that ran
    whole has none), or when a name picks another test than the one that ran past the limit. The output of the result
    returned is that of the new runs only.
    """
    if len(names) == len(result.tests):
        cases = list(result.tests)
        parts: list[tuple[str, bats_file.FileResult]] = []
        seconds = result.seconds
        for position, case in enumerate(result.tests):
            if case.passed:
                continue
            again = run_tests(result.path, [names[position]], environment, bats_options)
            if [found.name for found in again.tests] != [case.name]:
                break
            cases[position] = again.tests[0]
            parts.append((f"{result.path}::{case.name}", again))
            seconds += again.tests[0].seconds - case.seconds
        else:
            joined = join_results(result.path, parts)
            return joined._replace(tests=tuple(cases), seconds=seconds)
    return bats_file.run_file(result.path, environment, bats_options)


def print_slowest(results: list[bats_file.FileResult]) -> None:
    """Print the slowest tests, slowest first."""
    cases = [(case.seconds, f"{result.path}::{case.name}") for result in results for case in result.tests]
    print(f"===== slowest {SLOWEST_COUNT} durations =====")
    for seconds, name in sorted(cases, reverse=True)[:SLOWEST_COUNT]:
        print(f"{seconds:.2f}s call {name}")


def run_all(files: list[str], declaration: select_rules.Declaration, seconds: dict[str, float], split_over: float,
            root: Path, jobs: int, environment: dict[str, str],
            bats_options: list[str]) -> tuple[list[bats_file.FileResult], int]:
    """Run the files, and the result of each and the count of files that ran again."""
    together = [path for path in files if not select_rules.matches_any(repo_path(path, root), declaration.alone)]
    by_themselves = [path for path in files if select_rules.matches_any(repo_path(path, root), declaration.alone)]

    def plan_groups(path: str) -> list[list[str]]:
        named = repo_path(path, root)
        if select_rules.matches_any(named, declaration.whole):
            return []
        return split_file(path, seconds.get(named, 0.0), split_over, environment, bats_options)

    def run_whole(path: str) -> list[bats_file.FileResult]:
        result = bats_file.run_file(path, environment, bats_options)
        print_file(result)
        return [result]

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        groups = list(pool.map(plan_groups, together))
    runs = run_beside(together, groups, jobs, environment, bats_options)
    # The names a file's tests were picked by: none for a file that ran whole, also one whose groups did not hold.
    picked = [[name for group in split for name in group] if parts else []
              for split, parts in zip(groups, runs, strict=True)]
    picked += [[] for _ in by_themselves]
    runs = [parts or run_whole(path) for path, parts in zip(together, runs, strict=True)]
    runs += [run_whole(path) for path in by_themselves]
    results: list[bats_file.FileResult] = []
    rerun_count = 0
    for path, names, parts in zip(together + by_themselves, picked, runs, strict=True):
        result = parts[0] if len(parts) == 1 else join_results(path, [(path, part) for part in parts])
        # A red process that failed in any other way than by the limit keeps the file from running again.
        if result.exit_code != 0 and all(part.exit_code == 0 or part.only_timed_out() for part in parts):
            rerun_count += 1
            late = ", ".join(case.name for case in result.failed_tests())
            print(f"===== {path}: past the limit beside other files ({late}); again by itself =====", flush=True)
            result = run_again(result, names, environment, bats_options)
            print_file(result, is_again=True)
        results.append(result)
    return results, rerun_count


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False,
                                     usage="%(prog)s --limit SECONDS [--jobs N] [--selection FILE|-] [--shard K/N] "
                                           "[--split-over SECONDS] [--write-seconds FILE] [bats options] "
                                           "[files or folders]")
    parser.add_argument("--limit", type=int, required=True, help="seconds one test may take")
    parser.add_argument("--jobs", type=int, help="files run at a time [the CPU count, or what the load line and "
                                                    f"the claims of ${PLATFORM_VARIABLE} leave]")
    parser.add_argument("--selection", help="the output of select_tests.py, from a file or `-` for the input")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="the repository's root [the current folder]")
    parser.add_argument("--shard", help=f"run only the k-th of N shards of the files, as `k/N` [${SHARD_VARIABLE}]")
    parser.add_argument("--split-over", type=float, default=split_rules.SPLIT_OVER_SECONDS,
                        help="split a file whose recorded seconds are over this into groups of its tests; 0 splits "
                             "none [%(default)s]")
    parser.add_argument("--write-seconds", type=Path, help="write each file's seconds of this run into this file")
    arguments, rest = parser.parse_known_args(argv)
    bats_options = [argument for argument in rest if argument.startswith("-")]
    paths = [argument for argument in rest if not argument.startswith("-")]
    if arguments.jobs is not None and arguments.jobs < 1:
        parser.error("--jobs is one or more")
    if arguments.split_over < 0:
        parser.error("--split-over is 0 or more")
    if bool(arguments.selection) == bool(paths):
        parser.error("name the bats files or folders to run, or --selection, and not both")
    shard_text = arguments.shard if arguments.shard is not None else os.environ.get(SHARD_VARIABLE, "")
    try:
        shard = shards.parse_shard(shard_text) if shard_text.strip() else None
        previous_seconds = (read_seconds(arguments.write_seconds, str(arguments.write_seconds))
                            if arguments.write_seconds else {})
    except shards.ShardError as error:
        print(f"run_bats: {error}", file=sys.stderr)
        return EXIT_USAGE

    selection = None
    if arguments.selection:
        text = sys.stdin.read() if arguments.selection == "-" else Path(arguments.selection).read_text(encoding="utf-8")
        selection = select_rules.parse_report(text)
        if selection is None:
            print("run_bats: no `test-select:` line in the selection; the selector failed or printed nothing",
                  file=sys.stderr)
            return EXIT_USAGE
    files = list(selection.files) if selection else expand(paths)
    if not files and not selection:
        parser.error("no bats file under the paths named")
    with held_parallel(arguments.jobs) as jobs:
        return run_selection(arguments, selection, files, shard, previous_seconds, jobs, bats_options)


def run_selection(arguments: argparse.Namespace, selection: select_rules.Selection | None, files: list[str],
                  shard: shards.Shard | None, previous_seconds: dict[str, float], jobs: int,
                  bats_options: list[str]) -> int:
    """Run the selected or named files `jobs` at a time and print what the run did; the exit code of the run."""
    if selection:
        print(f"{selection.summary()} {PARALLEL_FIELD}{jobs}")
        for line in selection.detail_lines():
            print(line)
    if shard:
        try:
            files = take_shard(files, shard, arguments.root)
        except shards.ShardError as error:
            print(f"run_bats: {error}", file=sys.stderr)
            return EXIT_USAGE

    started = time.monotonic()
    results: list[bats_file.FileResult] = []
    rerun_count = 0
    if files:
        missing = missing_program()
        if missing:
            print(f"run_bats: {missing}", file=sys.stderr)
            return EXIT_ENVIRONMENT
        environment = {**os.environ, "BATS_TEST_TIMEOUT": str(arguments.limit)}
        try:
            seconds = read_seconds(arguments.root / SECONDS_FILE, SECONDS_FILE) if arguments.split_over else {}
        except shards.ShardError as error:
            print(f"run_bats: {error}", file=sys.stderr)
            return EXIT_USAGE
        results, rerun_count = run_all(files, read_declaration(arguments.root), seconds, arguments.split_over,
                                       arguments.root, jobs, environment, bats_options)
    print_slowest(results)
    red = [result for result in results if result.exit_code != 0]
    kind = selection.kind if selection else select_rules.KIND_ALL
    not_selected_count = selection.not_selected_count if selection else 0
    shard_field = f" shard={shard.label()}" if shard else ""
    print(f"bats: kind={kind}{shard_field} files={len(files)} not-selected={not_selected_count} red={len(red)} "
          f"again-by-itself={rerun_count} jobs={jobs} seconds={time.monotonic() - started:.1f}")
    for result in red:
        print(f"bats: red: {result.path}")
    if arguments.write_seconds:
        write_seconds(arguments.write_seconds, previous_seconds, results, arguments.root)
    return EXIT_RED if red else 0


if __name__ == "__main__":
    sys.exit(main())
