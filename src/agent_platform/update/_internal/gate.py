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


def ci_of(url: str, commit: str, *, gh: str) -> tuple[str, str]:
    """GitHub Actions' answer for a commit of the repository at `url`: (`success`/`failure`/`pending`/`unknown`, reason)."""
    name = ci_state.slug(url)
    if name is None:
        return ci_state.UNKNOWN, f"{url} is not a GitHub URL"
    try:
        done = subprocess.run([gh, "api", f"repos/{name}/commits/{commit}/check-runs?per_page=100"],
                              capture_output=True, text=True)
    except OSError as error:
        return ci_state.UNKNOWN, f"{gh} cannot be started: {error}"
    if done.returncode != 0:
        return ci_state.UNKNOWN, f"{gh} api exited {done.returncode}: {done.stderr.strip()[-200:]}"
    try:
        return ci_state.summarize(json.loads(done.stdout))
    except ValueError:
        return ci_state.UNKNOWN, f"{gh} api answered something that is not JSON"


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
            failure = run(command, folder, platform)
            if failure:
                return failure
        return None
    finally:
        subprocess.run(["git", "-C", str(checkout), "worktree", "remove", "--force", str(folder)], capture_output=True)
        shutil.rmtree(folder, ignore_errors=True)


def run(command: tuple[str, ...], cwd: Path, platform: Platform) -> str | None:
    """Run one command; None when it exits 0, else what to say about it (its words and the end of its output)."""
    shown = " ".join(command)
    try:
        done = subprocess.run(list(command), cwd=cwd, capture_output=True, text=True,
                              env={**os.environ, "AGENT_PLATFORM_ROOT": str(platform.root)})
    except OSError as error:
        return f"{shown}: {error}"
    if done.returncode == 0:
        return None
    return f"{shown} exited {done.returncode}: {(done.stderr or done.stdout).strip()[-OUTPUT_TAIL:]}"
