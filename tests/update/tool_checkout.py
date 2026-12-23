"""A made-up platform with one auto-updated tool, its remote and the fakes that watch what `platform update` does to it.

Used by the tests of `platform update` (test_update.py, test_gate.py).
"""
import dataclasses
import json
import subprocess
from pathlib import Path

import pytest

from agent_platform.core.manifest import Manifest, RepoEntry, ServiceEntry
from agent_platform.core.platform import Platform
from agent_platform.update import record, update
from agent_platform.update._internal import gate
from conftest import git, remote

# Logs every call. `bootout` takes the service out of its list and `bootstrap` puts it back; `print` answers not listed (113)
# while it is out (a `stuck` file keeps `bootout` from taking it out), else running with the pid in the `old-pid` file (one that no process has, when there is none), or not
# running while the `down` file exists. A `bootstrap` while the process of `old-pid` still runs adds the line `old-process-alive`.
LAUNCHCTL = """#!/bin/sh
echo "$@" >> "{log}"
case "$1" in
  bootout) [ -e "{stuck}" ] || touch "{out}" ;;
  bootstrap) rm -f "{out}"; if kill -0 "$(cat "{old_pid}" 2>/dev/null)" 2>/dev/null; then echo old-process-alive >> "{log}"; fi ;;
  print)
    if [ -e "{out}" ]; then exit 113; fi
    if [ -e "{down}" ]; then printf '\\tstate = not running\\n'; else printf '\\tstate = running\\n\\tpid = %s\\n' "$(cat "{old_pid}" 2>/dev/null || echo 2147483646)"; fi ;;
esac
exit 0
"""


# A gh that logs its calls and answers: the pull requests of a commit from `pulls.json` (none when it is not there), the
# check-runs of a commit from `ci-<commit>.json` when there is one, else from `ci.json` (an error when it is not there),
# the tree of a commit from `tree-<commit>.json` and the check suite of an id from `suite-<id>.json` (an error when it
# is not there).
GH = r"""#!/bin/sh
echo "$@" >> "{log}"
case "$2" in
  */pulls) cat "{answers}/pulls.json" 2>/dev/null || echo "[]" ;;
  */git/commits/*) cat "{answers}/tree-${{2##*/}}.json" || exit 4 ;;
  */check-suites/*) cat "{answers}/suite-${{2##*/}}.json" || exit 4 ;;
  *) commit=$(echo "$2" | sed 's#.*/commits/\([^/]*\)/.*#\1#')
     cat "{answers}/ci-$commit.json" 2>/dev/null || cat "{answer}" || exit 4 ;;
esac
"""


class Made:
    """A platform with one auto-updated tool cloned from a made-up remote, and the files the fakes look at."""

    def __init__(self, tmp_path: Path) -> None:
        self.url = remote(tmp_path, "tool", "develop", {"backend/app.py": "a = 1\n", "docs/use.md": "use\n"})
        self.platform = Platform(root=tmp_path / "root", home=tmp_path / "home")
        self.checkout = self.platform.root / "tools/tool"
        git("clone", "-q", "-b", "develop", self.url, str(self.checkout))
        self.built = tmp_path / "built.txt"
        self.broken = tmp_path / "prepare-fails"
        self.busy = tmp_path / "busy"
        self.down = tmp_path / "down"
        self.old_pid = tmp_path / "old-pid"
        self.stuck = tmp_path / "stuck"
        self.log = tmp_path / "launchctl.log"
        self.launchctl = tmp_path / "launchctl"
        self.launchctl.write_text(LAUNCHCTL.format(log=self.log, down=self.down, out=tmp_path / "out", old_pid=self.old_pid, stuck=self.stuck))
        self.launchctl.chmod(0o755)
        self.ci_answer = tmp_path / "ci.json"
        self.ci_log = tmp_path / "gh.log"
        self.gh = tmp_path / "gh"
        self.gh.write_text(GH.format(log=self.ci_log, answer=self.ci_answer, answers=tmp_path))
        self.gh.chmod(0o755)
        self.upstream = tmp_path / "upstream"
        git("clone", "-q", "-b", "develop", self.url, str(self.upstream))
        repo = RepoEntry(name="tool", url=self.url, path="tools/tool", branch="develop",
                         prepare=("sh", "-c", f'test ! -e "{self.broken}" && echo built >> "{self.built}"'),
                         auto_update=True, restart_on=("backend/",), hold_restart=("test", "-e", str(self.busy)))
        services = (_service("com.example.tool", keep_alive=True), _service("com.example.hourly", keep_alive=False))
        self.manifest = Manifest(folders=(), roles=("state",), envs="envs", repos=(repo,), services=services)

    def push(self, files: dict[str, str]) -> None:
        """Commit `files` upstream, as a merge on the remote would."""
        for relative, text in files.items():
            (self.upstream / relative).parent.mkdir(parents=True, exist_ok=True)
            (self.upstream / relative).write_text(text)
        git("add", ".", cwd=self.upstream)
        git("-c", "user.name=t", "-c", "user.email=noreply@github.com", "commit", "-q", "-m", "change", cwd=self.upstream)
        git("push", "-q", "origin", "develop", cwd=self.upstream)

    def run(self) -> tuple[list[str], int]:
        """One `platform update`."""
        return update.update(self.manifest, self.platform, launchctl=str(self.launchctl), gh=str(self.gh))

    def declare(self, **fields) -> None:
        """Change fields of the tool's repository entry (`require_ci`, `verify`, ...)."""
        repo = dataclasses.replace(self.manifest.repos[0], **fields)
        self.manifest = dataclasses.replace(self.manifest, repos=(repo,))

    def ci(self, *runs: tuple[str, str, str | None]) -> None:
        """Make GitHub answer with these check runs: (name, status, conclusion)."""
        self.ci_answer.write_text(json.dumps({"check_runs": [
            {"name": name, "status": status, "conclusion": conclusion} for name, status, conclusion in runs]}))

    def ci_of_pull(self, number: int, merged_as: str, head: str, *runs: tuple[str, str, str | None],
                   same_tree: bool = True, own: tuple[tuple[str, str, str | None], ...] = (),
                   parent_at: str | None = None, suite_at: str | None = None, started: str | None = None) -> None:
        """Make GitHub say the commit `merged_as` was made by pull request `number`, whose head `head` has these check
        runs and the same tree as the commit unless `same_tree` is False. The commit has no run of its own, or the runs
        `own`. With `parent_at` the commit has one parent (`<merged_as>-parent`) committed at that time. The head's runs
        belong to a check suite created at `suite_at` (a run given as a 4-tuple names the time of its own suite), and
        began at `started`."""
        self.ci(*own)
        for commit, tree in ((merged_as, "tree-a"), (head, "tree-a" if same_tree else "tree-b")):
            (self.ci_answer.parent / f"tree-{commit}.json").write_text(json.dumps({"tree": {"sha": tree}}))
        if parent_at is not None:
            parent = f"{merged_as}-parent"
            (self.ci_answer.parent / f"tree-{merged_as}.json").write_text(json.dumps(
                {"tree": {"sha": "tree-a" if same_tree else "tree-c"}, "parents": [{"sha": parent}]}))
            (self.ci_answer.parent / f"tree-{parent}.json").write_text(json.dumps({"committer": {"date": parent_at}}))
        (self.ci_answer.parent / "pulls.json").write_text(json.dumps(
            [{"number": number, "merge_commit_sha": merged_as, "head": {"sha": head}}]))
        suites: dict[str, int] = {}
        check_runs = []
        for name, status, conclusion, *rest in runs:
            at = rest[0] if rest else suite_at
            run = {"name": name, "status": status, "conclusion": conclusion, "started_at": started}
            if at is not None:
                run["check_suite"] = {"id": suites.setdefault(at, 100 + len(suites))}
            check_runs.append(run)
        for at, suite in suites.items():
            (self.ci_answer.parent / f"suite-{suite}.json").write_text(json.dumps({"id": suite, "created_at": at}))
        (self.ci_answer.parent / f"ci-{head}.json").write_text(json.dumps({"check_runs": check_runs}))

    def held_back(self) -> dict | None:
        """What the update recorded as holding the tool back."""
        return self.record().get("held_back")

    def record(self) -> dict:
        """What the update left for the tool in state/platform/update.json."""
        return record.load(self.platform)["repos"]["tool"]

    def restarts(self) -> list[str]:
        """The `bootstrap` calls the made-up launchctl received: a restart takes the service out and loads it again."""
        return [call for call in self.calls() if call.startswith("bootstrap")]

    def calls(self) -> list[str]:
        """Every call the made-up launchctl received, in order."""
        return self.log.read_text().splitlines() if self.log.exists() else []

    def head(self, checkout: Path) -> str:
        """The commit a checkout is at."""
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=checkout, capture_output=True, text=True).stdout.strip()


def _service(label: str, *, keep_alive: bool) -> ServiceEntry:
    """A service of the made-up tool."""
    return ServiceEntry(label=label, tool="tool", working_directory="{root}", program=("true",), logs="{root}/x",
                        keep_alive=keep_alive)


@pytest.fixture()
def made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Made:
    monkeypatch.setattr(update, "SETTLE_S", 0)
    monkeypatch.setattr(update, "START_WAIT_S", 0.2)
    monkeypatch.setattr(update, "LOOK_INTERVAL_S", 0.01)
    # The commits of a test are always seconds old; a test of the asking again puts the age back.
    monkeypatch.setattr(gate, "NEW_HEAD_AGE_S", 0)
    return Made(tmp_path)
