"""Bring each auto-updated checkout to the head of its branch, then sync, prepare and restart what the change needs.

Called by `platform update`, which the platform's resident service runs every few minutes on every machine, so a
change merged anywhere reaches each machine's running copy without anyone carrying it there. A checkout on
another branch, with local changes, or diverged from its branch is left alone and reported. What could not be
finished (a failed step, or a restart held while the tool says it is busy) is kept in state/platform/update.json
and done on the next run, even when no new commit has arrived. The record also keeps the commit the steps were
last owed for (`applied`), so a checkout someone pulled by hand still gets the sync, prepare and restart its move
needs on the next run. At the end of each run the plists of the resident
services are made again from the declaration, the services that have none installed yet are installed and started, and
those whose installed plist differs are reloaded (service_reload.py); on a switched-over machine the links and
commands the declaration holds that have nothing at their place in the home are put in (entry_points.py). Then each
agent's machine-state checks are started in a process of their own, which the run does not wait for, when a repository
took a new commit this run or the agent's output is an hour old (resident_checks.py). A repository can
also ask for more before a new head is taken: GitHub's Actions green on it (`require_ci`), commands that pass in a fresh checkout of it (`verify`),
and an `activate` command after the move that puts the checkout back if it fails; a machine can stand a repository
still with `freeze`. What was held back, and why, is in the record. Whoever kicks the update while a run may be going on
first makes the rerun mark, and a run that finds it newer than its own start goes through everything once more.
"""
import os
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Callable

from agent_platform._common import launchd
from agent_platform.build.build import BuildError, prepare_repo, prepare_service, sync_env
from agent_platform.core.manifest import Manifest, RepoEntry, ServiceEntry
from agent_platform.core.platform import Platform
from agent_platform.update import (entry_points, lock as update_lock, log_rotation, record as update_record,
                                   resident_checks, service_reload, timing_log)
from agent_platform.update._internal import busy, ci_state, command_cost, fetch_errors, gate, order, rerun_mark, steps
from agent_platform.update._internal.command_cost import CommandCost
from agent_platform.update._internal.timeline import Timeline
from agent_platform.update.record import FETCH_FAILURES_ALLOWED

# A restarted service must be seen running within this time, and still running as the same process SETTLE_S
# later: a backend that fails on its first request or a missing file exits within seconds of starting.
START_WAIT_S = 30.0
SETTLE_S = 5.0
LOOK_INTERVAL_S = 0.5
# bootout returns before a service with open terminals has left launchd; waiting for it to leave is the same wait as in
# the cutover.
STOP_WAIT_S = 30.0
# A restart waits this long for the old process to end: a backend with open screens and terminals took over a minute to
# end under a load of 40, and a new one started before that could not take the port.
RESTART_STOP_WAIT_S = 180.0
# A fetch that hangs (a half-open connection) would keep the lock and stop every later run; past this it is a failed
# fetch of the connection kind.
FETCH_TIMEOUT_S = 120
# ssh waits for ever on a connection that went quiet, so a fetch is made to see one within about 15 s (the connect, then
# the keepalives that went unanswered) and is tried once more at once, rather than sit out FETCH_TIMEOUT_S and wait for
# the next run.
SSH_CONNECT_TIMEOUT_S = 10
SSH_ALIVE_INTERVAL_S = 5
SSH_ALIVE_COUNT = 3
# Why a repository was held back (the record's `held_back.why`).
HELD_FROZEN = "frozen"
HELD_CI_RED = "ci-red"
HELD_CI_PENDING = "ci-pending"
HELD_CI_UNKNOWN = "ci-unknown"
HELD_VERIFY = "verify-failed"
HELD_ACTIVATE = "activate-failed"
# The stages whose seconds go into the timing log besides the steps (steps.py names those): the ones of a repository,
# and the ones of the run.
STAGE_INSPECT = "inspect"
STAGE_FETCH = "fetch"
STAGE_GATE = "gate"
STAGE_VERIFY = "verify"
STAGE_MOVE = "move"
STAGE_HOLD = "hold"
STAGE_LOCK = "lock"
STAGE_RELOAD = "reload"
STAGE_ROTATE = "rotate"


class UpdateError(RuntimeError):
    """A step of one repository's update failed; the message names the step."""


class FetchError(UpdateError):
    """Fetching a repository's branch failed; the next run tries again. `kind` is one of fetch_errors.py."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


def update(manifest: Manifest, platform: Platform, *, launchctl: str = "launchctl", gh: str = "gh",
           reload_manifest: Callable[[], Manifest] | None = None,
           seconds: list[float] | None = None, front: timing_log.FrontTime | None = None) -> tuple[list[str], int]:
    """Update every repository marked `auto_update`, install the services newly declared and reload those whose plist
    changed, then cut the services' logs that grew too large; return the lines and the failures.

    A repository with nothing to do adds no line. Only one update runs at a time on a platform. Each run that took
    the lock adds one line to the timing log (timing_log.py), with the seconds of each stage, a line or not. `reload_manifest` reads
    the manifest files again, since a repository this run pulled may be the manifest's own; without it the manifest
    given is used. A list given as `seconds` is filled with the seconds the stage of each returned line took (see
    `with_seconds`). `front` is what came before the run (timing_log.py); it goes into the first pass's line only.

    A run does one more pass under the same lock when the rerun mark (rerun_mark.py) was made or touched after the run
    began, and that is the last: the mark is not looked at again. Each pass adds its own line to the timing log.
    """
    first = Timeline()
    again: Timeline | None = None
    try:
        with ExitStack() as held:
            with first.measure(None, STAGE_LOCK):
                held.enter_context(update_lock.hold(platform))
            started_s = time.time()
            failures = _run(manifest, platform, first, launchctl=launchctl, gh=gh, reload_manifest=reload_manifest,
                            front=front)
            requested_s = rerun_mark.requested_since(platform, started_s)
            if requested_s is not None:
                # Asked during the run, so its fetch may have been before the change: once more under the same lock,
                # and no more after that, so that a caller asking again cannot keep it going.
                again = Timeline()
                asked_at = datetime.fromtimestamp(requested_s).astimezone().isoformat(timespec="seconds")
                again.add([f"rerun   requested at {asked_at} during the run"])
                failures += _run(manifest, platform, again, launchctl=launchctl, gh=gh,
                                 reload_manifest=reload_manifest)
    except update_lock.UpdateRunningError:
        first.add(["skip    another update is running"])
        failures = 0
    runs = [first] if again is None else [first, again]
    if seconds is not None:
        seconds[:] = [each for run in runs for each in run.seconds]
    return [line for run in runs for line in run.lines], failures


def _run(manifest: Manifest, platform: Platform, timeline: Timeline, *, launchctl: str, gh: str,
         reload_manifest: Callable[[], Manifest] | None, front: timing_log.FrontTime | None = None) -> int:
    """One pass of the update under the lock the caller holds: the repositories, the declarations, the agents' checks and
    the log rotation, with its lines and its one line of the timing log; return the failures."""
    record = update_record.load(platform)
    uv = shutil.which("uv") or "uv"
    applied_before = _applied_heads(record["repos"])
    try:
        failures = _update_repos(manifest, platform, record["repos"], timeline, launchctl=launchctl, uv=uv, gh=gh)
        with timeline.measure(None, STAGE_RELOAD):
            more, failed = _apply_declarations(manifest, platform, record, reload_manifest,
                                               launchctl=launchctl, uv=uv)
        timeline.add(more)
    finally:
        update_record.save(platform, record)
    failures += resident_checks.run_due(platform, timeline, pulled=_has_moved(applied_before, record["repos"]))
    with timeline.measure(None, STAGE_ROTATE):
        rotated, rotate_failed = log_rotation.rotate_logs(manifest, platform)
    timeline.add(rotated)
    return failures + failed + rotate_failed + _write_timing(platform, timeline, front)


def _applied_heads(repos: dict[str, dict]) -> dict[str, str]:
    """The commit each repository's steps were last owed for, of those the record has one for."""
    return {name: entry["applied"] for name, entry in repos.items() if entry.get("applied")}


def _has_moved(before: dict[str, str], repos: dict[str, dict]) -> bool:
    """Whether a repository the record knew a commit of is at another one now: it took a new commit, by the update's
    pull or by hand. A repository first seen in this run has nothing to move from."""
    return any(repos.get(name, {}).get("applied") != commit for name, commit in before.items())


def _write_timing(platform: Platform, timeline: Timeline, front: timing_log.FrontTime | None) -> int:
    """Add this run's line to the timing log; a file that cannot be written is a line and a failure, not a stop."""
    try:
        timing_log.append(platform, at=datetime.now().astimezone().isoformat(timespec="seconds"),
                          total_s=timeline.elapsed_s(), stage_times=timeline.stage_times, front=front)
    except OSError as error:
        timeline.add([f"failed  {timing_log.TIMING_FILE}: not written: {error}"])
        return 1
    return 0


def with_seconds(lines: list[str], seconds: list[float], total_s: float) -> list[str]:
    """The lines of an update for the log: each ends with ` (<seconds>s)`, its stage's time, and when there are
    lines a last one gives the seconds of the whole run (`total_s`). A run that made no line makes none."""
    if not lines:
        return []
    return [f"{line} ({took:.1f}s)" for line, took in zip(lines, seconds, strict=True)] + [
        f"total   platform update ({total_s:.1f}s)"]


def reload_services(labels: list[str], manifest: Manifest, platform: Platform, *,
                    launchctl: str = "launchctl") -> tuple[list[str], int]:
    """Reload or install the named services now (`platform reload`), whatever `update` would have left to a person."""
    try:
        with update_lock.hold(platform):
            record = update_record.load(platform)
            try:
                return service_reload.reload_labels(labels, manifest, platform, record["services"],
                                                    launchctl=launchctl, uv=shutil.which("uv") or "uv",
                                                    waits=_waits())
            finally:
                update_record.save(platform, record)
    except update_lock.UpdateRunningError:
        return ["failed  another update is running; run it again in a minute"], 1


def restartable(repo: RepoEntry, services: tuple[ServiceEntry, ...]) -> list[ServiceEntry]:
    """The repository's resident services that a change restarts: not one that is stopped on purpose."""
    return [service for service in services if service.tool == repo.name and service.keep_alive and not service.stopped]


@dataclass
class _RepoRun:
    """One repository's turn in a run: its record, and the lines it made before its turn came."""

    repo: RepoEntry
    earlier: dict
    owed: list[str]
    entry: dict
    now: str
    # What a repository made before it failed is not kept, as the lines of a failed update never were.
    made: Timeline
    # Looked at and ready to fetch; False for one that was left alone, or failed, in the look.
    fetching: bool = False


@dataclass(frozen=True)
class _FailedTry:
    """The first try of a fetch that a second one made good: what kind of failure it was, and its seconds."""

    kind: str
    seconds: float


@dataclass(frozen=True)
class _Fetched:
    """What one repository's fetch came to, made on its own thread: its seconds, the first try when that failed and a
    second one fetched, and the error when it failed."""

    seconds: float
    failed_try: _FailedTry | None = None
    error: FetchError | None = None


def _update_repos(manifest: Manifest, platform: Platform, repos: dict[str, dict], timeline: Timeline, *,
                  launchctl: str, uv: str, gh: str) -> int:
    """Update each auto-updated repository and return the failures; `repos` is the record's `repos` part and is
    updated in place, and the lines go into `timeline`.

    Each repository is looked at first, then the fetches of those to take are all made at once, since a fetch is
    seconds of waiting on the network and none needs another's. Then they are taken one at a time, in the order
    order.py gives: a branch with a new head first, the newest head first, and those that run `verify` commands after the
    others.
    """
    runs = {repo.name: _start_run(repo, repos) for repo in manifest.repos if repo.auto_update}
    failures = 0
    for run in runs.values():
        failures += _attempt(run, partial(_look_at, platform, run))
    fetching = [run for run in runs.values() if run.fetching]
    fetched = _fetch_all(platform, fetching)
    for run in fetching:
        run.made.record(run.repo.name, STAGE_FETCH, fetched[run.repo.name].seconds)
    committed_at = _new_head_times(platform, [run for run in fetching if fetched[run.repo.name].error is None])
    verified = frozenset(name for name, run in runs.items() if run.repo.verify)
    for name in order.processing_order(list(runs), committed_at, verified):
        run = runs[name]
        if run.fetching:
            run.made.resume()
            failures += _attempt(run, partial(_update_repo, manifest, platform, run, fetched[name],
                                              launchctl=launchctl, uv=uv, gh=gh))
        timeline.add_all(run.made)
        run.entry["checked_at"] = run.now
        repos[name] = run.entry
    return failures


def _start_run(repo: RepoEntry, repos: dict[str, dict]) -> _RepoRun:
    """The turn of one repository, from what the record holds of it."""
    earlier = repos.get(repo.name, {})
    owed = list(earlier.get("owed", []))
    entry = {"owed": owed, "error": None, "fetch_failures": 0, "applied": earlier.get("applied")}
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    return _RepoRun(repo=repo, earlier=earlier, owed=owed, entry=entry, now=now, made=Timeline())


def _attempt(run: _RepoRun, work: Callable[[], None]) -> int:
    """Do one part of a repository's turn; a failure of the update becomes the repository's line and, when it counts,
    a failure (returned as 1), and the repository takes no further part."""
    try:
        work()
    except FetchError as error:
        run.fetching = False
        _count_fetch_failure(run.entry, run.earlier, error, run.now)
        if run.entry["fetch_failures"] < FETCH_FAILURES_ALLOWED:
            run.made.replace_with([f"skip    {run.repo.path}: fetch failed ({error.kind}): {error} (tried again next run)"])
            return 0
        run.made.replace_with([f"failed  {run.repo.path}: fetch failed ({error.kind}): {error} "
                               f"({run.entry['fetch_failures']} runs in a row)"])
        return 1
    except UpdateError as error:
        run.fetching = False
        run.entry["error"] = str(error)
        run.made.replace_with([f"failed  {run.repo.path}: {error} "
                               f"(left for the next run: {', '.join(run.owed) or 'nothing'})"])
        return 1
    return 0


def _fetch_all(platform: Platform, runs: list[_RepoRun]) -> dict[str, _Fetched]:
    """Fetch the branch of each repository at once, on a thread each, and return what each came to by name."""
    if not runs:
        return {}
    with ThreadPoolExecutor(max_workers=len(runs)) as pool:
        futures = {run.repo.name: pool.submit(_fetch_timed, platform.repo_dir(run.repo), run.repo.branch) for run in runs}
    return {name: future.result() for name, future in futures.items()}


def _fetch_timed(checkout: Path, branch: str) -> _Fetched:
    """`_fetch` with its seconds; a failed fetch is returned, not raised, to be told in the repository's turn."""
    started = time.monotonic()
    try:
        failed_try = _fetch(checkout, branch)
    except FetchError as error:
        return _Fetched(time.monotonic() - started, error=error)
    return _Fetched(time.monotonic() - started, failed_try)


def _new_head_times(platform: Platform, runs: list[_RepoRun]) -> dict[str, int]:
    """For each fetched repository whose branch now has a head the checkout is not at, the time that commit was made.
    One that cannot be asked is left out, and says why in its own turn."""
    committed_at: dict[str, int] = {}
    for run in runs:
        checkout = platform.repo_dir(run.repo)
        try:
            target = _git(checkout, "rev-parse", f"refs/remotes/origin/{run.repo.branch}")
            if target != _git(checkout, "rev-parse", "HEAD"):
                committed_at[run.repo.name] = int(_git(checkout, "log", "-1", "--format=%ct", target))
        except (UpdateError, ValueError):
            continue
    return committed_at


def _count_fetch_failure(entry: dict, earlier: dict, error: FetchError, now: str) -> None:
    """Write a failed fetch into the repository's record: runs in a row (of any kind), how many of each kind, since when."""
    entry["fetch_failures"] = earlier.get("fetch_failures", 0) + 1
    kinds = dict(earlier.get("fetch_kinds", {})) if earlier.get("fetch_failures", 0) else {}
    kinds[error.kind] = kinds.get(error.kind, 0) + 1
    entry["fetch_kinds"] = kinds
    entry["fetch_kind"] = error.kind
    entry["fetch_failing_since"] = earlier.get("fetch_failing_since", now) if earlier.get("fetch_failures", 0) else now
    entry["error"] = str(error)


def _apply_declarations(manifest: Manifest, platform: Platform, record: dict,
                        reload_manifest: Callable[[], Manifest] | None, *, launchctl: str,
                        uv: str) -> tuple[list[str], int]:
    """Install and reload the services, and put in the links and commands, as the manifest files declare them now."""
    try:
        current = reload_manifest() if reload_manifest else manifest
    except (OSError, ValueError, KeyError, TypeError) as error:
        return [f"failed  services: the manifest files cannot be read: {error}"], 1
    unknown = [f"note    manifest: keys this code does not know yet: {', '.join(current.unknown_keys)}; "
               f"the next run reads them"] if current.unknown_keys else []
    lines, failures = service_reload.reload_services(current, platform, record["services"], launchctl=launchctl,
                                                     uv=uv, waits=_waits())
    placed, failed = entry_points.place_entry_points(current, platform, record["entry_points"])
    return unknown + lines + placed, failures + failed


def _look_at(platform: Platform, run: _RepoRun) -> None:
    """Look at one checkout before anything is fetched: say so when it is left alone (not cloned, frozen, on another
    branch, local changes), else mark it as one to fetch."""
    repo, timeline = run.repo, run.made
    checkout = platform.repo_dir(repo)
    if not (checkout / ".git").exists():
        timeline.add([f"skip    {repo.path}: not cloned"])
        return
    if repo.freeze:
        run.entry["held_back"], fresh = _held(HELD_FROZEN, None, repo.freeze, run.earlier.get("held_back"), run.now)
        timeline.add([f"frozen  {repo.path}: {repo.freeze}"] if fresh else [])
        return
    with timeline.measure(repo.name, STAGE_INSPECT):
        branch = _git(checkout, "rev-parse", "--abbrev-ref", "HEAD")
        has_local_changes = branch == repo.branch and bool(_git(checkout, "status", "--porcelain", "--untracked-files=no"))
    if branch != repo.branch:
        timeline.add([f"skip    {repo.path}: on {branch}, not {repo.branch}"])
        return
    if has_local_changes:
        timeline.add([f"skip    {repo.path}: local changes"])
        return
    run.fetching = True


def _update_repo(manifest: Manifest, platform: Platform, run: _RepoRun, fetched: _Fetched, *, launchctl: str,
                 uv: str, gh: str) -> None:
    """Move one fetched checkout forward and run the steps it owes; `run.owed` is left holding what is still to do.

    `run.entry` is the repository's record for this run: what is held back is written into it, from what the record
    held before. The lines go into `run.made`, each stage (the move, then every step) with its own seconds.
    """
    repo, owed, entry, now, timeline = run.repo, run.owed, run.entry, run.now, run.made
    held_before = run.earlier.get("held_back")
    checkout = platform.repo_dir(repo)
    if fetched.error:
        raise fetched.error
    if fetched.failed_try is not None:
        timeline.add([f"retried {repo.path}: fetch failed ({fetched.failed_try.kind}) in "
                      f"{fetched.failed_try.seconds:.0f}s, fetched again"])
    head = _git(checkout, "rev-parse", "HEAD")
    target = _git(checkout, "rev-parse", f"refs/remotes/origin/{repo.branch}")
    services = restartable(repo, manifest.services)
    applied = _applied_base(checkout, entry["applied"], head)
    if applied != head:
        # Someone moved the checkout forward outside the update (a pull by hand): owe what that move needs.
        changed = _git(checkout, "diff", "--name-only", applied, head).splitlines()
        owed[:] = steps.merged(owed, steps.steps_after(repo, changed, services=services))
        timeline.add([f"caught  {repo.path} {applied[:7]}..{head[:7]} moved outside the update ({len(changed)} files)"])
    entry["applied"] = head
    owed_before = list(owed)
    came_from = None
    if head != target:
        if subprocess.run(["git", "merge-base", "--is-ancestor", head, target], cwd=checkout).returncode != 0:
            timeline.add([f"skip    {repo.path}: {repo.branch} has diverged from origin/{repo.branch}"])
            return
        take, notes = _commit_to_take(platform, repo, checkout, head, target, entry, held_before, now, timeline,
                                      gh=gh)
        timeline.add(notes)
        if take is not None:
            with timeline.measure(repo.name, STAGE_MOVE):
                _git(checkout, "merge", "-q", "--ff-only", take)
                changed = _git(checkout, "diff", "--name-only", head, take).splitlines()
            owed[:] = steps.merged(owed, steps.steps_after(repo, changed, services=services))
            timeline.add([f"pulled  {repo.path} {head[:7]}..{take[:7]} ({len(changed)} files)"])
            entry["applied"] = take
            came_from = head
    elif held_before and held_before["why"] == HELD_ACTIVATE and held_before.get("commit") == head and repo.activate:
        # Someone brought the checkout to the commit whose activation failed: say whether it works now.
        owed[:] = steps.merged(owed, [steps.ACTIVATE])
    for step in list(owed):
        restarted = steps.restarted_by(step, services)
        hold = _holding(restarted, manifest, checkout, timeline, repo.name)
        if hold:
            timeline.add([f"held    {repo.path}: restart waits while `{' '.join(hold)}` says busy"])
            break
        with timeline.measure(repo.name, step):
            if step == steps.ACTIVATE:
                timeline.add(_activate(platform, repo, checkout, came_from, owed, owed_before, entry, held_before, now))
            else:
                # A restart takes one service at a time, so that each service's line says its own seconds.
                for service in restarted or [None]:
                    timeline.add(_run_step(manifest, platform, repo, step, service, launchctl=launchctl, uv=uv))
        owed.remove(step)


def _applied_base(checkout: Path, applied: str | None, head: str) -> str:
    """The commit the steps were last owed for when the checkout has since moved forward from it, else `head`.

    Nothing recorded (the first run), the same commit, or a commit `head` does not descend from (a reset back)
    gives `head`: only a forward move can be read as changed files the running copy has not taken.
    """
    if not applied or applied == head:
        return head
    descends = subprocess.run(["git", "merge-base", "--is-ancestor", applied, head], cwd=checkout,
                              capture_output=True).returncode == 0
    return applied if descends else head


def _commit_to_take(platform: Platform, repo: RepoEntry, checkout: Path, head: str, target: str, entry: dict,
                    held_before: dict | None, now: str, timeline: Timeline, *,
                    gh: str) -> tuple[str | None, list[str]]:
    """The commit to move the checkout to, and the lines to print; the commit is None when nothing may be taken.

    That is the new head `target`, or, while the Actions of `target` are still running, the newest commit behind it
    whose Actions are green. The reason for taking less or nothing is written into `entry`. The seconds GitHub's
    answers took (`gate`) and the fresh checkout's checks (`verify`) go into `timeline`.
    """
    take = target
    notes: list[str] = []
    if _refused_before(held_before, take):
        entry["held_back"] = held_before
        return None, []
    if repo.require_ci:
        with timeline.measure(repo.name, STAGE_GATE):
            answer = gate.ci_of_new_head(repo.url, target, checkout, gh=gh,
                                         committed_at=float(_git(checkout, "log", "-1", "--format=%ct", target)))
            state, reason = answer.state, answer.reason
            green = gate.newest_green(repo.url, target, head, checkout, gh=gh) if state == ci_state.PENDING else None
        if answer.questions > 1:
            notes = [f"asked   {repo.path}: about {target[:7]} {answer.questions} times in {answer.waited_s:.0f}s, "
                     f"waiting for GitHub to know the merge: {state}"]
        if state == ci_state.PENDING:
            if green is None:
                return None, notes + _hold_back(repo, target, HELD_CI_PENDING, reason, entry, held_before, now)
            take, green_reason = green
            detail = f"{reason}; moved to the newest green commit {take[:7]} behind it ({green_reason})"
            entry["held_back"], _ = _held(HELD_CI_PENDING, target, detail, held_before, now)
            notes += [f"partial {repo.path}: head {target[:7]} is still running, so moved to {take[:7]}, "
                      f"the newest commit behind it with green Actions"]
            if _refused_before(held_before, take):
                entry["held_back"] = held_before
                return None, []
        elif state != ci_state.GREEN:
            why = HELD_CI_RED if state == ci_state.RED else HELD_CI_UNKNOWN
            return None, notes + _hold_back(repo, target, why, reason, entry, held_before, now)
    if repo.verify:
        costs: list[CommandCost] = []
        with timeline.measure(repo.name, STAGE_VERIFY):
            failure = gate.verify(checkout, repo.name, take, repo.verify, platform, costs=costs)
        timeline.add_cost(repo.name, STAGE_VERIFY, command_cost.total(costs))
        if failure:
            return None, _hold_back(repo, take, HELD_VERIFY, f"verify failed: {failure}", entry, held_before, now)
    return take, notes


def _refused_before(held_before: dict | None, commit: str) -> bool:
    """Whether `commit` was refused for failing its checks or its activation: not run again until the head moves."""
    return bool(held_before) and held_before.get("commit") == commit and held_before["why"] in (HELD_VERIFY, HELD_ACTIVATE)


def _hold_back(repo: RepoEntry, target: str, why: str, detail: str, entry: dict, held_before: dict | None,
               now: str) -> list[str]:
    """Record that the head `target` is not taken, and return the line for it (empty when this was already said)."""
    entry["held_back"], fresh = _held(why, target, detail, held_before, now)
    return [f"held    {repo.path}: {target[:7]} not taken: {detail}"] if fresh else []


def _held(why: str, commit: str | None, detail: str, before: dict | None, now: str) -> tuple[dict, bool]:
    """The record of a repository held back, and whether it is news: the same reason on the same commit keeps its date."""
    same = bool(before) and before["why"] == why and before.get("commit") == commit
    return {"why": why, "commit": commit, "detail": detail, "since": before["since"] if same else now}, not same


def _activate(platform: Platform, repo: RepoEntry, checkout: Path, came_from: str | None, owed: list[str],
              owed_before: list[str], entry: dict, held_before: dict | None, now: str) -> list[str]:
    """Run the repository's `activate`; when it fails right after a move, put the checkout back where it was."""
    failure = gate.run(repo.activate, checkout, platform, timeout_s=gate.ACTIVATE_TIMEOUT_S)
    if failure is None:
        return [f"activate {repo.path} ({' '.join(repo.activate)})"]
    commit = _git(checkout, "rev-parse", "HEAD")
    entry["held_back"], _ = _held(HELD_ACTIVATE, commit, failure, held_before, now)
    if came_from is None:
        raise UpdateError(f"activate failed on {commit[:7]}: {failure}")
    _git(checkout, "checkout", "-q", "-B", repo.branch, came_from)
    entry["applied"] = came_from
    again = gate.run(repo.activate, checkout, platform, timeout_s=gate.ACTIVATE_TIMEOUT_S)
    owed[:] = owed_before
    raise UpdateError(f"activate failed on {commit[:7]}, back at {came_from[:7]}"
                      f"{'' if again is None else ' (activating that failed too)'}: {failure}")


def _holding(services: list[ServiceEntry], manifest: Manifest, checkout: Path, timeline: Timeline,
             repo_name: str) -> tuple[str, ...]:
    """The command that says one of `services`, which a step would take down, is busy, or an empty tuple when none does.

    Asking runs the hold commands, which may take their time, so a restart's asking is a stage (`hold`) of `timeline`.
    """
    if not services:
        return ()
    with timeline.measure(repo_name, STAGE_HOLD):
        for service in services:
            hold = steps.hold_for(service, manifest)
            if hold and busy.is_busy(hold, checkout):
                return hold
    return ()


def _run_step(manifest: Manifest, platform: Platform, repo: RepoEntry, step: str, service: ServiceEntry | None, *,
              launchctl: str, uv: str) -> list[str]:
    """Run one step for one repository and return its lines; `service` is the one a restart is for.

    A restart left with no service (it was taken off the list while its restart was owed) has nothing to do.
    """
    lines = []
    try:
        if step == steps.SYNC_ENV:
            return [sync_env(manifest, platform, repo, uv)]
        if step == steps.PREPARE:
            return [prepare_repo(manifest, platform, repo)]
        if service and service.prepare and step.startswith(steps.SERVICE_PREFIX):
            lines.append(prepare_service(manifest, platform, service))
    except BuildError as error:
        raise UpdateError(str(error)) from error
    except OSError as error:
        raise UpdateError(f"{step} {repo.name}: {error}") from error
    if step != steps.RESTART and not step.startswith(steps.SERVICE_PREFIX):
        raise UpdateError(f"{repo.name}: unknown step {step}")
    if service is None:
        return lines
    _restart(platform, launchctl, service.label)
    return [*lines, f"restart {service.label}"]


def _restart(platform: Platform, launchctl: str, label: str) -> None:
    """Restart a loaded service: take it out, wait until its old process has ended and let go of its port, load it
    again, and return once it runs and still runs as the same process a moment later.

    `kickstart -k` starts the new process while the old one is still ending; under load the new one then could not take
    the port, exited, and launchd's own restart came two minutes later. A failure after the service was taken out
    loads it again, so that a failed restart does not leave it down.
    """
    plist = platform.in_home(f"Library/LaunchAgents/{label}.plist")
    waits = _waits()
    old_pid = launchd.running_pid(launchctl, label)
    try:
        launchd.bootout(launchctl, label, wait_s=RESTART_STOP_WAIT_S, look_s=waits.look_s)
        launchd.wait_until_exited(old_pid, wait_s=RESTART_STOP_WAIT_S, look_s=waits.look_s)
        # Something else (the client's watchdog) may have loaded it while it was out.
        if not launchd.is_loaded(launchctl, label):
            launchd.bootstrap(launchctl, plist)
        launchd.wait_until_running(launchctl, label, waits)
    except launchd.LaunchdError as error:
        raise UpdateError(f"restart {label}: {error}{_load_again(launchctl, label, plist)}") from error


def _load_again(launchctl: str, label: str, plist: Path) -> str:
    """Load a service that a failed restart left out of launchd; what to add to the failure message."""
    if launchd.is_loaded(launchctl, label):
        return ""
    try:
        launchd.bootstrap(launchctl, plist)
    except launchd.LaunchdError as error:
        return f" (and it could not be loaded again: {error})"
    return " (loaded again)"


def _waits() -> launchd.Waits:
    """The waits for launchd, read from this module's values when called."""
    return launchd.Waits(stop_s=STOP_WAIT_S, start_s=START_WAIT_S, settle_s=SETTLE_S, look_s=LOOK_INTERVAL_S)


def _fetch(checkout: Path, branch: str) -> _FailedTry | None:
    """Fetch the branch, once more at once when the first try failed on the connection, or because another git process
    moved the same ref meanwhile; a failure that stays becomes a FetchError that says what kind it is.

    Returns None, or the failed first try when the second one fetched.
    """
    environment = _fetch_environment(checkout)
    started = time.monotonic()
    try:
        _fetch_once(checkout, branch, environment)
    except FetchError as error:
        if error.kind not in fetch_errors.WORTH_A_SECOND_TRY:
            raise
        failed_try = _FailedTry(error.kind, time.monotonic() - started)
    else:
        return None
    _fetch_once(checkout, branch, environment)
    return failed_try


def _fetch_once(checkout: Path, branch: str, environment: dict[str, str] | None) -> None:
    """One `git fetch` of the branch, at most FETCH_TIMEOUT_S; a failure becomes a FetchError."""
    try:
        done = subprocess.run(["git", "fetch", "-q", "origin", branch], cwd=checkout, capture_output=True, text=True,
                              timeout=FETCH_TIMEOUT_S, env=environment)
    except subprocess.TimeoutExpired as error:
        raise FetchError(fetch_errors.CONNECTION, f"git fetch: no answer in {FETCH_TIMEOUT_S} s") from error
    if done.returncode != 0:
        raise FetchError(fetch_errors.classify(done.stderr),
                         f"git fetch: exited {done.returncode}: {done.stderr.strip()[-300:]}")


def _fetch_environment(checkout: Path) -> dict[str, str] | None:
    """This process's environment with the ssh options that make a quiet connection fail early, or None (leave the
    environment as it is) when whoever runs the update has named the ssh command themselves."""
    own_ssh = ("GIT_SSH_COMMAND", "GIT_SSH")
    configured = subprocess.run(["git", "config", "--get", "core.sshCommand"], cwd=checkout, capture_output=True)
    if any(name in os.environ for name in own_ssh) or configured.returncode == 0:
        return None
    options = (f"-o ConnectTimeout={SSH_CONNECT_TIMEOUT_S} -o ServerAliveInterval={SSH_ALIVE_INTERVAL_S} "
               f"-o ServerAliveCountMax={SSH_ALIVE_COUNT}")
    return os.environ | {"GIT_SSH_COMMAND": f"ssh {options}"}


def _git(checkout: Path, *args: str) -> str:
    """Run one git command in a checkout and return its output; a failure becomes an UpdateError."""
    done = subprocess.run(["git", *args], cwd=checkout, capture_output=True, text=True)
    if done.returncode != 0:
        raise UpdateError(f"git {args[0]}: exited {done.returncode}: {done.stderr.strip()[-300:]}")
    return done.stdout.strip()
