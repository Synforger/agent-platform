"""Run shell test scripts in parallel, stop one that runs past the time limit, and name the slowest.

Called by a Taskfile task and by CI, with the limit and the shell test scripts to run:

  python3 .tooling/runners/run_scripts.py --limit <seconds> [--jobs N] [--shard k/N] <script>...
  TEST_SHARD=2/3 python3 .tooling/runners/run_scripts.py --limit <seconds> <script>...

The limit is the repository's value. Each script runs under bash in its own process, `--jobs` of them at a time; the
scripts `alone` in `.tooling/repo/test-select.txt` run one by one after the others. Without `--jobs` the count is the
number of CPUs, unless `$AGENT_PLATFORM_ROOT` names a platform folder on the machine: then the count is 1 while its
load line (`state/platform/load-line.json`) is `narrow` or `stop`, and else what the CPUs leave after the counts the
other running runners claim in `state/platform/heavy-claims/`, never below 1. With the variable set a run claims its
count there, also with `--jobs`, and removes the claim when it ends (the rules are those of run_bats.py).
A script that runs past the limit is stopped with what it started. After the first script that is red (failed or out
of time) no other script starts; the ones running end by themselves and the run is red. A script's output is printed
whole under its header, when it ends, so scripts that ran beside each other do not interleave. The slowest are printed
in pytest's `--durations` form, so a reader of pytest output reads these too.
With a shard `k/N` the scripts are split into N shards of about the same weight, and only the k-th runs: a CI job each.
A script weighs its seconds in `.tooling/repo/test-seconds.txt`, or 1 when that file does not name it (shards.py).
Exit codes: 0 green, 1 red, 2 a command line, shard or seconds file this cannot use.
"""

from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.dont_write_bytecode = True

import held_parallel  # noqa: E402
import repo_inputs  # noqa: E402
import running_scripts  # noqa: E402
import select_rules  # noqa: E402
import shards  # noqa: E402

SLOWEST_COUNT = 10
EXIT_RED = 1
EXIT_USAGE = 2
WEIGHT_WITHOUT_SECONDS = 1.0


def print_result(result: running_scripts.ScriptResult, limit_seconds: float) -> None:
    """Print one script's whole output under its header, and the line that says why it is red when it is."""
    print(f"{shards.file_header(str(result.path), result.seconds)}\n{result.output}", end="", flush=True)
    if result.is_timed_out():
        print(f"TIMEOUT {result.path}: stopped after {limit_seconds:g}s (the limit per script)", flush=True)
    elif result.is_red():
        print(f"FAIL {result.path}: exit {result.exit_code}", flush=True)


def print_slowest(results: list[running_scripts.ScriptResult]) -> None:
    """Print the slowest scripts, slowest first."""
    slowest = sorted(((result.seconds, result.path) for result in results), reverse=True)[:SLOWEST_COUNT]
    print(f"===== slowest {SLOWEST_COUNT} durations =====")
    for seconds, script in slowest:
        print(f"{seconds:.2f}s call {script}")


def run_beside(scripts: list[Path], jobs: int, running: running_scripts.RunningScripts,
               limit_seconds: float) -> list[running_scripts.ScriptResult]:
    """Run the scripts `jobs` at a time and print each when it ends; no script starts after one is red."""
    results: list[running_scripts.ScriptResult] = []
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        try:
            for future in as_completed([pool.submit(running.run, script) for script in scripts]):
                result = future.result()
                if result is None:
                    continue
                results.append(result)
                print_result(result, limit_seconds)
        except KeyboardInterrupt:
            running.stop_all()
            raise
    return results


def run_all(scripts: list[Path], alone: tuple[str, ...], root: Path, jobs: int,
            limit_seconds: float) -> list[running_scripts.ScriptResult]:
    """Run the scripts `jobs` at a time and then the ones declared alone one by one, and the result of each that ran."""
    running = running_scripts.RunningScripts(limit_seconds)

    def is_alone(script: Path) -> bool:
        return select_rules.matches_any(repo_inputs.repo_path(str(script), root), alone)

    together = [script for script in scripts if not is_alone(script)]
    by_themselves = [script for script in scripts if is_alone(script)]
    results = run_beside(together, jobs, running, limit_seconds)
    for script in by_themselves:
        result = running.run(script)
        if result is None:
            break
        results.append(result)
        print_result(result, limit_seconds)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("--limit", type=float, required=True, help="seconds one script may take")
    parser.add_argument("--jobs", type=int, help="scripts run at a time [the CPU count, or what the load line and "
                                                    f"the claims of ${held_parallel.PLATFORM_VARIABLE} leave]")
    parser.add_argument("--shard", help="run only the k-th of N shards of the scripts, as `k/N` "
                                        f"[${repo_inputs.SHARD_VARIABLE}]")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="the repository's root [the current folder]")
    parser.add_argument("scripts", nargs="+", type=Path, help="test scripts to run")
    arguments = parser.parse_args(argv)
    if arguments.jobs is not None and arguments.jobs < 1:
        parser.error("--jobs is one or more")

    scripts = arguments.scripts
    try:
        shard = repo_inputs.read_shard(arguments.shard)
        if shard:
            taken = repo_inputs.take_shard([str(script) for script in scripts], shard, arguments.root,
                                           lambda path: WEIGHT_WITHOUT_SECONDS, "scripts")
            scripts = [Path(path) for path in taken]
    except shards.ShardError as error:
        print(f"run_scripts: {error}", file=sys.stderr)
        return EXIT_USAGE

    started = time.monotonic()
    alone = repo_inputs.read_declaration(arguments.root).alone
    with held_parallel.held_parallel(arguments.jobs) as jobs:
        results = run_all(scripts, alone, arguments.root, jobs, arguments.limit)
    print_slowest(results)
    red = [result for result in results if result.is_red()]
    shard_field = f" shard={shard.label()}" if shard else ""
    print(f"scripts:{shard_field} files={len(scripts)} not-started={len(scripts) - len(results)} red={len(red)} "
          f"jobs={jobs} seconds={time.monotonic() - started:.1f}")
    for result in red:
        print(f"scripts: red: {result.path}")
    return EXIT_RED if red else 0


if __name__ == "__main__":
    sys.exit(main())
