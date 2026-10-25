"""Bring each auto-updated checkout to the head of its branch, then sync, prepare and restart what the change needs.

Called by `platform update`, which the platform's resident service runs every few minutes on every machine, so a
change merged anywhere reaches each machine's running copy without anyone carrying it there. A checkout on
another branch, with local changes, or diverged from its branch is left alone and reported. What could not be
finished (a failed step, or a restart held while the tool says it is busy) is kept in state/platform/update.json
and done on the next run, even when no new commit has arrived.
"""
import fcntl
import json
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

from agent_platform._common import launchd
from agent_platform.build.build import BuildError, prepare_repo, sync_env
from agent_platform.core.manifest import Manifest, RepoEntry
from agent_platform.core.platform import Platform
from agent_platform.update._internal import steps

RECORD_FILE = "state/platform/update.json"
LOCK_FILE = "state/platform/update.lock"
# A restarted service must be seen running within this time, and still running as the same process SETTLE_S
# later: a backend that fails on its first request or a missing file exits within seconds of starting.
START_WAIT_S = 30.0
SETTLE_S = 5.0
LOOK_INTERVAL_S = 0.5
# Another job fetching the same checkout at the same moment (such as a build of the iPhone app from a worktree)
# can make one fetch fail on a ref lock. Count a fetch as failed only when it fails this many runs in a row.
FETCH_FAILURES_ALLOWED = 3


class UpdateError(RuntimeError):
    """A step of one repository's update failed; the message names the step."""


class FetchError(UpdateError):
    """Fetching a repository's branch failed; the next run tries again."""


def update(manifest: Manifest, platform: Platform, *, launchctl: str = "launchctl") -> tuple[list[str], int]:
    """Update every repository marked `auto_update`; return the lines of what was done and how many failed.

    A repository with nothing to do adds no line. Only one update runs at a time on a platform.
    """
    lock_path = platform.root / LOCK_FILE
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return ["skip    another update is running"], 0
        record = _load_record(platform)
        uv = shutil.which("uv") or "uv"
        lines: list[str] = []
        failures = 0
        for repo in manifest.repos:
            if not repo.auto_update:
                continue
            earlier = record.get(repo.name, {})
            owed = list(earlier.get("owed", []))
            entry = {"owed": owed, "error": None, "fetch_failures": 0}
            try:
                lines += _update_repo(manifest, platform, repo, owed, launchctl=launchctl, uv=uv)
            except FetchError as error:
                entry["fetch_failures"] = earlier.get("fetch_failures", 0) + 1
                entry["error"] = str(error)
                if entry["fetch_failures"] < FETCH_FAILURES_ALLOWED:
                    lines.append(f"skip    {repo.path}: {error} (tried again next run)")
                else:
                    failures += 1
                    lines.append(f"failed  {repo.path}: {error} ({entry['fetch_failures']} runs in a row)")
            except UpdateError as error:
                failures += 1
                entry["error"] = str(error)
                lines.append(f"failed  {repo.path}: {error} (left for the next run: {', '.join(owed) or 'nothing'})")
            entry["checked_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
            record[repo.name] = entry
        _save_record(platform, record)
        return lines, failures


def _update_repo(manifest: Manifest, platform: Platform, repo: RepoEntry, owed: list[str], *, launchctl: str,
                 uv: str) -> list[str]:
    """Move one checkout forward and run the steps it owes; `owed` is left holding what is still to do."""
    checkout = platform.repo_dir(repo)
    if not (checkout / ".git").exists():
        return [f"skip    {repo.path}: not cloned"]
    branch = _git(checkout, "rev-parse", "--abbrev-ref", "HEAD")
    if branch != repo.branch:
        return [f"skip    {repo.path}: on {branch}, not {repo.branch}"]
    if _git(checkout, "status", "--porcelain", "--untracked-files=no"):
        return [f"skip    {repo.path}: local changes"]
    try:
        _git(checkout, "fetch", "-q", "origin", repo.branch)
    except UpdateError as error:
        raise FetchError(str(error)) from error
    head = _git(checkout, "rev-parse", "HEAD")
    target = _git(checkout, "rev-parse", f"refs/remotes/origin/{repo.branch}")
    labels = [service.label for service in manifest.services if service.tool == repo.name and service.keep_alive]
    lines = []
    if head != target:
        if subprocess.run(["git", "merge-base", "--is-ancestor", head, target], cwd=checkout).returncode != 0:
            return [f"skip    {repo.path}: {repo.branch} has diverged from origin/{repo.branch}"]
        _git(checkout, "merge", "-q", "--ff-only", target)
        changed = _git(checkout, "diff", "--name-only", head, target).splitlines()
        owed[:] = steps.merged(owed, steps.steps_after(repo, changed, has_services=bool(labels)))
        lines.append(f"pulled  {repo.path} {head[:7]}..{target[:7]} ({len(changed)} files)")
    for step in list(owed):
        if step == steps.RESTART and repo.hold_restart and _busy(repo, checkout):
            lines.append(f"held    {repo.path}: restart waits while `{' '.join(repo.hold_restart)}` says busy")
            break
        lines += _run_step(manifest, platform, repo, step, labels, launchctl=launchctl, uv=uv)
        owed.remove(step)
    return lines


def _run_step(manifest: Manifest, platform: Platform, repo: RepoEntry, step: str, labels: list[str], *,
              launchctl: str, uv: str) -> list[str]:
    """Run one step for one repository and return its lines."""
    try:
        if step == steps.SYNC_ENV:
            return [sync_env(manifest, platform, repo, uv)]
        if step == steps.PREPARE:
            return [prepare_repo(manifest, platform, repo)]
    except BuildError as error:
        raise UpdateError(str(error)) from error
    for label in labels:
        _restart(launchctl, label)
    return [f"restart {label}" for label in labels]


def _busy(repo: RepoEntry, checkout: Path) -> bool:
    """Whether the repository's `hold_restart` command says the tool is busy (it exits 0)."""
    return subprocess.run(list(repo.hold_restart), cwd=checkout, capture_output=True).returncode == 0


def _restart(launchctl: str, label: str) -> None:
    """Restart a loaded service in place and return once it runs, and still runs as the same process a moment later."""
    target = f"{launchd.domain()}/{label}"
    done = subprocess.run([launchctl, "kickstart", "-k", target], capture_output=True, text=True)
    if done.returncode != 0:
        raise UpdateError(f"restart {label}: kickstart exited {done.returncode}: {done.stderr.strip()[-300:]}")
    deadline = time.monotonic() + START_WAIT_S
    while (pid := _running_pid(launchctl, target)) is None:
        if time.monotonic() > deadline:
            raise UpdateError(f"restart {label}: not running {START_WAIT_S:g} s after kickstart")
        time.sleep(LOOK_INTERVAL_S)
    time.sleep(SETTLE_S)
    if _running_pid(launchctl, target) != pid:
        raise UpdateError(f"restart {label}: process {pid} did not stay up for {SETTLE_S:g} s")


def _running_pid(launchctl: str, target: str) -> int | None:
    """The process id of a running service, from `launchctl print`; None when it is not running."""
    done = subprocess.run([launchctl, "print", target], capture_output=True, text=True)
    fields = launchd.print_fields(done.stdout) if done.returncode == 0 else {}
    pid = fields.get("pid", "")
    return int(pid) if fields.get("state") == "running" and pid.isdigit() else None


def _git(checkout: Path, *args: str) -> str:
    """Run one git command in a checkout and return its output; a failure becomes an UpdateError."""
    done = subprocess.run(["git", *args], cwd=checkout, capture_output=True, text=True)
    if done.returncode != 0:
        raise UpdateError(f"git {args[0]}: exited {done.returncode}: {done.stderr.strip()[-300:]}")
    return done.stdout.strip()


def _load_record(platform: Platform) -> dict:
    """What earlier runs left: per repository, the steps it still owes and the last error."""
    path = platform.root / RECORD_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _save_record(platform: Platform, record: dict) -> None:
    """Write the record for the next run (and for anyone checking why a machine is behind)."""
    path = platform.root / RECORD_FILE
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
