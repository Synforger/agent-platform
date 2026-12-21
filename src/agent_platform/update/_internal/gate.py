"""Run what decides whether a new head may be taken: GitHub's answer for the commit, a fresh checkout's checks, the activation.

Called by update.py. It starts `gh`, `git` and the commands a repository declares, and reads their exit status.
"""
import json
import os
import re
import shutil
import signal
import subprocess
from datetime import datetime
from pathlib import Path

from agent_platform.core.platform import Platform
from agent_platform.update._internal import ci_state, command_cost
from agent_platform.update._internal.command_cost import CommandCost

VERIFY_DIR = "cache/platform/verify"
# How much of a failed command's output is kept for the record and `platform check`.
OUTPUT_TAIL = 500
# How a test runner names a test that failed (bats and TAP, pytest, go test). These lines go first, since the end of
# the output often holds only what passed after it.
FAILED_TEST_LINE = re.compile(r"^(?:not ok |FAILED |--- FAIL)")
FAILED_TESTS_SHOWN = 5
# The whole output of the last command that failed, replaced by the next failure.
FAILURE_LOG = "state/platform/logs/last-failed-check.log"
# How long each may take before it counts as failed. A command that hangs would keep the update's lock, and every
# repository's update would stop behind it until someone killed it.
GH_TIMEOUT_S = 60
VERIFY_TIMEOUT_S = 600
ACTIVATE_TIMEOUT_S = 300
# How many commits behind a running head are looked at for one whose Actions are green: merges that follow every ~10
# minutes still leave an hour of heads to look through.
GREEN_ANCESTOR_LOOKBACK = 10
WORKFLOWS = ".github/workflows"
# The `on:` key of a workflow at the start of a line (YAML 1.1 reads a bare `on` as true, so some files quote it), and
# an event under it that is `push`, as a key or as an item of its list.
ON_KEY = re.compile(r"""^(?:on|"on"|'on')\s*:(?P<value>.*)$""")
PUSH_EVENT = re.compile(r"^\s+(?:-\s*)?push\s*(?::|$)")


def ci_of(url: str, commit: str, checkout: Path, *, gh: str) -> tuple[str, str]:
    """GitHub Actions' answer for a commit of the repository at `url`: (`success`/`failure`/`pending`/`unknown`, reason).

    The commit's own runs decide when they have finished. While they are still running, or when there are none yet
    but its workflows run on a push, the answer is `success` if the commit is the one a pull request made with the
    same tree as that pull request's head, or with every check run on the head created after the develop commit the
    merge was made on, and every check run on the head is green: the merge changed nothing the pull request did not
    already test, so the commit does not wait for the same checks again. A run of the commit
    that already failed is never overridden. Otherwise such a commit is `pending`, since a pull request's run may
    test only what that pull request touched and the push run tests everything.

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
        state, reason = ci_state.summarize(payload)
        if state == ci_state.PENDING:
            same_tree = _green_on_same_tree(gh, name, commit)
            if same_tree:
                return ci_state.GREEN, same_tree
        return state, reason
    if _runs_on_push(checkout, commit):
        same_tree = _green_on_same_tree(gh, name, commit)
        if same_tree:
            return ci_state.GREEN, same_tree
        return ci_state.PENDING, "no run on this commit yet, and its workflows run on a push: waiting for that run"
    pulls, error = _gh_json(gh, f"repos/{name}/commits/{commit}/pulls")
    if error:
        return ci_state.UNKNOWN, error
    made_it = _pull_that_made(pulls, commit)
    if made_it is None:
        return ci_state.summarize(payload)
    payload, error = _gh_json(gh, f"repos/{name}/commits/{made_it['head']['sha']}/check-runs?per_page=100")
    if error:
        return ci_state.UNKNOWN, error
    state, reason = ci_state.summarize(payload)
    return state, f"{reason} on PR #{made_it['number']}, which made this commit"


def _pull_that_made(pulls: object, commit: str) -> dict | None:
    """The pull request among `pulls` whose merge made `commit`, or None."""
    return next((pull for pull in pulls or [] if pull.get("merge_commit_sha") == commit), None)


def _green_on_same_tree(gh: str, name: str, commit: str) -> str | None:
    """Why `commit` needs no run of its own, or None when it does.

    It needs none when it was made by a pull request whose head has every check run finished green, and the merge
    changed nothing those runs did not test: either the commit has the same tree as the head, or the runs' suites were
    created after the develop commit the merge was made on (its first parent) came to be (`_suites_after_parent`). Any question GitHub
    cannot answer counts as None, so the caller keeps waiting.
    """
    pulls, error = _gh_json(gh, f"repos/{name}/commits/{commit}/pulls")
    made_it = None if error else _pull_that_made(pulls, commit)
    if made_it is None:
        return None
    head = made_it["head"]["sha"]
    payload, error = _gh_json(gh, f"repos/{name}/commits/{head}/check-runs?per_page=100")
    if error or ci_state.summarize(payload)[0] != ci_state.GREEN:
        return None
    made = _commit_of(gh, name, commit)
    head_tree = ((_commit_of(gh, name, head) or {}).get("tree") or {}).get("sha")
    commit_tree = ((made or {}).get("tree") or {}).get("sha")
    if commit_tree is not None and commit_tree == head_tree:
        return f"the tree of PR #{made_it['number']}, green on its head {head[:7]}"
    parent = _first_parent_of(made)
    parent_commit = None if parent is None else _commit_of(gh, name, parent)
    if parent_commit is not None and _suites_after_parent(gh, name, payload, parent_commit):
        return f"PR #{made_it['number']} green on its head {head[:7]}, run after develop's last move {parent[:7]}"
    return None


def _first_parent_of(commit: dict | None) -> str | None:
    """The sha of the commit a merge commit was made on (its first parent), or None when it has none."""
    parents = (commit or {}).get("parents")
    if not isinstance(parents, list) or not parents or not isinstance(parents[0], dict):
        return None
    return parents[0].get("sha") or None


def _suites_after_parent(gh: str, name: str, check_runs: dict, parent: dict) -> bool:
    """Whether every check suite of the check runs (a skipped run left out) was created after `parent` was committed.

    A pull request's runs are on the merge of its head with develop as it was when the event that made their suite
    came. Develop moves only by a merge, and GitHub stamps the committer time of the commit it makes then. So when the
    earliest suite was created after the commit the merge was made on, develop did not move under those runs, and what
    they tested is what the merge made. The suite's time is used, not the run's: a re-run starts a new run on the
    merge of the first event, but its suite keeps the time of that event. A time that is missing or unreadable, a suite
    GitHub does not answer for, or no run to look at, counts as False.
    """
    parent_at = _time_of((parent.get("committer") or {}).get("date"))
    suites = {(run.get("check_suite") or {}).get("id") for run in check_runs.get("check_runs") or []
              if run.get("conclusion") != "skipped"}
    if parent_at is None or not suites or None in suites:
        return False
    created = []
    for suite in sorted(suites):
        payload, error = _gh_json(gh, f"repos/{name}/check-suites/{suite}")
        created.append(None if error or not isinstance(payload, dict) else _time_of(payload.get("created_at")))
    return None not in created and min(created) > parent_at


def _time_of(stamp: object) -> datetime | None:
    """A GitHub time (`2026-12-20T18:51:56Z`) as a moment, or None when it is not one."""
    try:
        moment = datetime.fromisoformat(stamp) if isinstance(stamp, str) else None
    except ValueError:
        return None
    return moment if moment is not None and moment.tzinfo is not None else None


def _commit_of(gh: str, name: str, commit: str) -> dict | None:
    """A commit as GitHub has it (its tree, parents and committer), or None when GitHub does not answer."""
    payload, error = _gh_json(gh, f"repos/{name}/git/commits/{commit}")
    return payload if not error and isinstance(payload, dict) else None


def newest_green(url: str, head: str, base: str, checkout: Path, *, gh: str) -> tuple[str, str] | None:
    """The newest commit behind `head` whose Actions are green, and why it is: (commit, reason); None when there is none.

    Looked at are the first-parent commits after `base` up to `head` (`head` itself left out), newest first, at most
    GREEN_ANCESTOR_LOOKBACK of them. A red, running or unknown one is passed over: a green commit further back is
    still a safe place to move to.
    """
    listed = subprocess.run(["git", "-C", str(checkout), "rev-list", "--first-parent", f"{base}..{head}"],
                            capture_output=True, text=True)
    if listed.returncode != 0:
        return None
    for commit in listed.stdout.split()[1:1 + GREEN_ANCESTOR_LOOKBACK]:
        state, reason = ci_of(url, commit, checkout, gh=gh)
        if state == ci_state.GREEN:
            return commit, reason
    return None


def _runs_on_push(checkout: Path, commit: str) -> bool:
    """Whether a workflow of `commit` runs on a push. Branch filters are not read: a run that may come is waited for."""
    listed = subprocess.run(["git", "-C", str(checkout), "ls-tree", "--name-only", f"{commit}:{WORKFLOWS}"],
                            capture_output=True, text=True)
    if listed.returncode != 0:
        return False
    for name in listed.stdout.split():
        if not name.endswith((".yml", ".yaml")):
            continue
        shown = subprocess.run(["git", "-C", str(checkout), "show", f"{commit}:{WORKFLOWS}/{name}"],
                               capture_output=True, text=True)
        if shown.returncode == 0 and _triggers_on_push(shown.stdout):
            return True
    return False


def _triggers_on_push(workflow: str) -> bool:
    """Whether the `on:` of a workflow names `push`: inline (`on: push`, `on: [push, …]`) or as an event under it."""
    lines = workflow.splitlines()
    for index, line in enumerate(lines):
        found = ON_KEY.match(line)
        if found is None:
            continue
        inline = found.group("value").split("#", 1)[0].strip()
        if inline:
            return re.search(r"\bpush\b", inline) is not None
        for inner in lines[index + 1:]:
            if not inner.strip() or inner.lstrip().startswith("#"):
                continue
            if not inner[0].isspace():
                return False
            if PUSH_EVENT.match(inner):
                return True
        return False
    return False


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
           platform: Platform, *, costs: list[CommandCost] | None = None) -> str | None:
    """Run each command in a fresh checkout of `commit`; None when all pass, else the first failure's text.

    The fresh checkout is a detached worktree under cache/ and is removed afterwards. The folder goes before the
    registrations are pruned: a run that was killed leaves both, and prune keeps the registration of a folder that
    still exists, so the other order leaves a registration with no folder and `worktree add` refuses it.
    When `costs` is given, the cost of each command that ran is added to it.
    """
    folder = platform.root / VERIFY_DIR / f"{name}-{commit[:12]}"
    shutil.rmtree(folder, ignore_errors=True)
    subprocess.run(["git", "-C", str(checkout), "worktree", "prune"], capture_output=True)
    folder.parent.mkdir(parents=True, exist_ok=True)
    added = subprocess.run(["git", "-C", str(checkout), "worktree", "add", "--detach", "-q", str(folder), commit],
                           capture_output=True, text=True)
    if added.returncode != 0:
        return f"checkout of {commit[:7]}: {added.stderr.strip()[-OUTPUT_TAIL:]}"
    try:
        for command in commands:
            failure = run(command, folder, platform, timeout_s=VERIFY_TIMEOUT_S, costs=costs)
            if failure:
                return failure
        return None
    finally:
        subprocess.run(["git", "-C", str(checkout), "worktree", "remove", "--force", str(folder)], capture_output=True)
        shutil.rmtree(folder, ignore_errors=True)


def run(command: tuple[str, ...], cwd: Path, platform: Platform, *, timeout_s: float,
        costs: list[CommandCost] | None = None) -> str | None:
    """Run one command; None when it exits 0, else what to say about it (its words and the end of its output).

    A command still running after `timeout_s` is killed with everything it started and counts as failed. When `costs`
    is given the command runs under `/usr/bin/time -l` and its cost is added to the list.
    """
    shown = " ".join(command)
    try:
        process = subprocess.Popen(list(command_cost.timed(command) if costs is not None else command), cwd=cwd,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
                                   env={**os.environ, "AGENT_PLATFORM_ROOT": str(platform.root)})
    except OSError as error:
        return f"{shown}: {error}"
    try:
        stdout, stderr = process.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        _kill_group(process)
        return f"{shown}: still running after {timeout_s:g} s, stopped"
    if costs is not None:
        cost, stderr = command_cost.split_report(stderr)
        if cost is not None:
            costs.append(cost)
    if process.returncode == 0:
        return None
    _keep_output(platform, shown, process.returncode, stdout, stderr)
    named = [line for line in (stdout + "\n" + stderr).splitlines() if FAILED_TEST_LINE.match(line)]
    ends = [stream.strip()[-OUTPUT_TAIL:] for stream in (stdout, stderr) if stream.strip()]
    return f"{shown} exited {process.returncode}: " + "\n".join(named[:FAILED_TESTS_SHOWN] + ends)


def _kill_group(process: subprocess.Popen) -> None:
    """Kill the command's process group (it runs in a group of its own) and collect what it left."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        # The group ended between the timeout and the kill; there is nothing left to stop.
        pass
    process.communicate()


def _keep_output(platform: Platform, shown: str, returncode: int, stdout: str, stderr: str) -> None:
    """Keep a failed command's whole output. Not being able to write it does not change the answer."""
    path = platform.root / FAILURE_LOG
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{shown} exited {returncode}\n--- stdout\n{stdout}\n--- stderr\n{stderr}", encoding="utf-8")
    except OSError:
        # The caller already reports the failure; the log only helps to read it.
        pass
