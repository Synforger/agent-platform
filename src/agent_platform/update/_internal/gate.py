"""Run what decides whether a new head may be taken: GitHub's answer for the commit, a fresh checkout's checks, the activation.

Called by update.py. It starts `gh`, `git` and the commands a repository declares, and reads their exit status.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

from agent_platform.core.platform import Platform
from agent_platform.update._internal import ci_state

VERIFY_DIR = "cache/platform/verify"
# How much of a failed command's output is kept for the record and `platform check`.
OUTPUT_TAIL = 500
# How long each may take before it counts as failed. A command that hangs would keep the update's lock, and every
# repository's update would stop behind it until someone killed it.
GH_TIMEOUT_S = 60
VERIFY_TIMEOUT_S = 600
ACTIVATE_TIMEOUT_S = 300


def ci_of(url: str, commit: str, *, gh: str) -> tuple[str, str]:
    """GitHub Actions' answer for a commit of the repository at `url`: (`success`/`failure`/`pending`/`unknown`, reason).

    A repository whose Actions run on pull requests only has no run on the commit a merge made; that commit is then
    judged by the runs on the head of the pull request that made it, as the agent's startup check does.
    """
    name = ci_state.slug(url)
    if name is None:
        return ci_state.UNKNOWN, f"{url} is not a GitHub URL"
    payload, error = _gh_json(gh, f"repos/{name}/commits/{commit}/check-runs?per_page=100")
    if error:
        return ci_state.UNKNOWN, error
    if payload.get("check_runs"):
        return ci_state.summarize(payload)
    pulls, error = _gh_json(gh, f"repos/{name}/commits/{commit}/pulls")
    if error:
        return ci_state.UNKNOWN, error
    made_it = next((pull for pull in pulls or [] if pull.get("merge_commit_sha") == commit), None)
    if made_it is None:
        return ci_state.summarize(payload)
    payload, error = _gh_json(gh, f"repos/{name}/commits/{made_it['head']['sha']}/check-runs?per_page=100")
    if error:
        return ci_state.UNKNOWN, error
    state, reason = ci_state.summarize(payload)
    return state, f"{reason} on PR #{made_it['number']}, which made this commit"


def _gh_json(gh: str, path: str) -> tuple[object, str | None]:
    """What `gh api <path>` answered, parsed, and None; or None and why there is no answer."""
    try:
        done = subprocess.run([gh, "api", path], capture_output=True, text=True, timeout=GH_TIMEOUT_S)
    except OSError as error:
        return None, f"{gh} cannot be started: {error}"
    except subprocess.TimeoutExpired:
        return None, f"{gh} api did not answer in {GH_TIMEOUT_S} s"
    if done.returncode != 0:
        return None, f"{gh} api exited {done.returncode}: {done.stderr.strip()[-200:]}"
    try:
        return json.loads(done.stdout), None
    except ValueError:
        return None, f"{gh} api answered something that is not JSON"


def verify(checkout: Path, name: str, commit: str, commands: tuple[tuple[str, ...], ...],
           platform: Platform) -> str | None:
    """Run each command in a fresh checkout of `commit`; None when all pass, else the first failure's text.

    The fresh checkout is a detached worktree under cache/ and is removed afterwards.
    """
    folder = platform.root / VERIFY_DIR / f"{name}-{commit[:12]}"
    subprocess.run(["git", "-C", str(checkout), "worktree", "prune"], capture_output=True)
    shutil.rmtree(folder, ignore_errors=True)
    folder.parent.mkdir(parents=True, exist_ok=True)
    added = subprocess.run(["git", "-C", str(checkout), "worktree", "add", "--detach", "-q", str(folder), commit],
                           capture_output=True, text=True)
    if added.returncode != 0:
        return f"checkout of {commit[:7]}: {added.stderr.strip()[-OUTPUT_TAIL:]}"
    try:
        for command in commands:
            failure = run(command, folder, platform, timeout_s=VERIFY_TIMEOUT_S)
            if failure:
                return failure
        return None
    finally:
        subprocess.run(["git", "-C", str(checkout), "worktree", "remove", "--force", str(folder)], capture_output=True)
        shutil.rmtree(folder, ignore_errors=True)


def run(command: tuple[str, ...], cwd: Path, platform: Platform, *, timeout_s: float) -> str | None:
    """Run one command; None when it exits 0, else what to say about it (its words and the end of its output).

    A command still running after `timeout_s` is killed and counts as failed."""
    shown = " ".join(command)
    try:
        done = subprocess.run(list(command), cwd=cwd, capture_output=True, text=True,
                              env={**os.environ, "AGENT_PLATFORM_ROOT": str(platform.root)}, timeout=timeout_s)
    except OSError as error:
        return f"{shown}: {error}"
    except subprocess.TimeoutExpired:
        return f"{shown}: still running after {timeout_s:g} s, stopped"
    if done.returncode == 0:
        return None
    return f"{shown} exited {done.returncode}: {(done.stderr or done.stdout).strip()[-OUTPUT_TAIL:]}"
