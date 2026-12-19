"""`platform update` with several repositories: their fetches are made at once, a repository with a new head is taken
before the ones with nothing to take (the newest first, the manifest's own repository last, and the ones with `verify` commands after
the others), and a failed fetch of one leaves the others alone."""
import json
import os
import subprocess
import threading
from pathlib import Path

import pytest

from agent_platform.core.manifest import Manifest, RepoEntry
from agent_platform.core.platform import Platform
from agent_platform.update import record, timing_log, update
from agent_platform.update._internal import order
from conftest import git, remote

real_run = subprocess.run
# Fetches that wait for each other this long are not made at once.
MEET_S = 10
# A time git takes as a date (it refuses a small number): the commits of the tests are made this many seconds after it.
SOME_DAY = 1_700_000_000


class Several:
    """A platform with one auto-updated repository per name, each cloned from its own made-up remote."""

    def __init__(self, tmp_path: Path, names: list[str], *, verified: tuple[str, ...] = ()) -> None:
        self.platform = Platform(root=tmp_path / "root", home=tmp_path / "home")
        self.upstreams: dict[str, Path] = {}
        repos = []
        for name in names:
            url = remote(tmp_path, name, "develop", {"backend/app.py": "a = 1\n"})
            git("clone", "-q", "-b", "develop", url, str(self.platform.root / "tools" / name))
            self.upstreams[name] = tmp_path / f"{name}-upstream"
            git("clone", "-q", "-b", "develop", url, str(self.upstreams[name]))
            repos.append(RepoEntry(name=name, url=url, path=f"tools/{name}", branch="develop", auto_update=True,
                                   verify=(("true",),) if name in verified else ()))
        self.manifest = Manifest(folders=(), roles=("state",), envs="envs", repos=tuple(repos), services=())

    def push(self, name: str, committed_at: int) -> None:
        """A commit on the remote of `name`, made at `committed_at` (seconds since the epoch)."""
        upstream = self.upstreams[name]
        (upstream / "backend/app.py").write_text(f"a = {committed_at}\n")
        git("add", ".", cwd=upstream)
        made_at = f"{committed_at} +0000"
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=noreply@github.com", "commit", "-q", "-m", "change"],
                       cwd=upstream, check=True, capture_output=True,
                       env=os.environ | {"GIT_AUTHOR_DATE": made_at, "GIT_COMMITTER_DATE": made_at})
        git("push", "-q", "origin", "develop", cwd=upstream)

    def run(self) -> tuple[list[str], int]:
        """One `platform update`."""
        return update.update(self.manifest, self.platform, launchctl="true", gh="true")

    def timing_line(self) -> dict:
        """The last line of the timing log."""
        path = self.platform.root / timing_log.TIMING_FILE
        return json.loads(path.read_text(encoding="utf-8").splitlines()[-1])

    def taken_order(self) -> list[str]:
        """The repositories in the order the last run took them, from the order of their stages in the timing log."""
        names = [each["repo"] for each in self.timing_line()["stages"] if each["repo"]]
        return list(dict.fromkeys(names))


def test_the_fetches_of_two_repositories_are_made_at_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    several = Several(tmp_path, ["a", "b"])
    meeting = threading.Barrier(2, timeout=MEET_S)

    def meets_the_other(command, **options):  # type: ignore[no-untyped-def]
        if command[:2] == ["git", "fetch"]:
            meeting.wait()
        return real_run(command, **options)

    monkeypatch.setattr(update.subprocess, "run", meets_the_other)
    assert several.run() == ([], 0)


def test_a_repository_with_a_new_head_is_taken_before_the_others_and_the_newest_first(tmp_path: Path) -> None:
    several = Several(tmp_path, ["a", "b", "manifest", "c", "d"])
    several.push("c", SOME_DAY + 1_000)
    several.push("d", SOME_DAY + 2_000)
    several.push("manifest", SOME_DAY + 3_000)
    lines, failures = several.run()
    assert failures == 0
    assert [line.split()[1] for line in lines if line.startswith("pulled")] == ["tools/d", "tools/c", "tools/manifest"]
    assert several.taken_order() == ["d", "c", "a", "b", "manifest"]


def test_a_repository_that_runs_verify_commands_is_taken_after_the_others_with_a_new_head(tmp_path: Path) -> None:
    several = Several(tmp_path, ["a", "b", "manifest", "c", "d"], verified=("d", "manifest"))
    several.push("a", SOME_DAY + 1_000)
    several.push("c", SOME_DAY + 2_000)
    several.push("d", SOME_DAY + 3_000)
    several.push("manifest", SOME_DAY + 4_000)
    lines, failures = several.run()
    assert failures == 0
    assert [line.split()[1] for line in lines if line.startswith("pulled")] == [
        "tools/c", "tools/a", "tools/d", "tools/manifest"]
    assert several.taken_order() == ["c", "a", "b", "d", "manifest"]


def test_the_order_of_the_manifest_is_kept_for_the_repositories_with_nothing_new(tmp_path: Path) -> None:
    several = Several(tmp_path, ["a", "manifest", "b", "c"])
    assert several.run() == ([], 0)
    assert several.taken_order() == ["a", "b", "c", "manifest"]


def test_the_order_puts_new_heads_first_newest_first_and_the_own_repository_last() -> None:
    names = ["a", "b", "c", order.OWN_REPO, "d"]
    assert order.processing_order(names, {}) == ["a", "b", "c", "d", order.OWN_REPO]
    assert order.processing_order(names, {"b": 5, "d": 9, order.OWN_REPO: 99}) == ["d", "b", "a", "c", order.OWN_REPO]
    assert order.processing_order(names, {"a": 5, "c": 5}) == ["a", "c", "b", "d", order.OWN_REPO]
    assert order.processing_order(names, {"a": 5, "b": 9, "c": 7}, frozenset({"b", "d"})) == [
        "c", "a", "d", "b", order.OWN_REPO]
    assert order.processing_order(names, {order.OWN_REPO: 99}, frozenset({order.OWN_REPO})) == [
        "a", "b", "c", "d", order.OWN_REPO]


def test_a_fetch_that_fails_for_one_repository_does_not_stop_the_others(tmp_path: Path) -> None:
    several = Several(tmp_path, ["a", "b", "c"])
    git("remote", "set-url", "origin", str(tmp_path / "nowhere.git"), cwd=several.platform.root / "tools/b")
    several.push("a", SOME_DAY + 1_000)
    several.push("c", SOME_DAY + 2_000)
    lines, failures = several.run()
    assert failures == 0
    assert [line.split()[0] for line in lines if "tools/b" in line] == ["skip"]
    assert [line.split()[1] for line in lines if line.startswith("pulled")] == ["tools/c", "tools/a"]
    records = record.load(several.platform)["repos"]
    assert records["b"]["fetch_failures"] == 1 and records["a"]["fetch_failures"] == 0 == records["c"]["fetch_failures"]
    assert subprocess.run(["git", "rev-parse", "HEAD"], cwd=several.platform.root / "tools/c", capture_output=True,
                          text=True).stdout == subprocess.run(["git", "rev-parse", "HEAD"], cwd=several.upstreams["c"],
                                                              capture_output=True, text=True).stdout


def test_the_timing_log_has_the_inspect_and_fetch_of_each_repository_one_after_the_other(tmp_path: Path) -> None:
    several = Several(tmp_path, ["a", "b", "c"])
    several.push("b", SOME_DAY + 1_000)
    several.run()
    stages = [(each["repo"], each["stage"]) for each in several.timing_line()["stages"] if each["repo"]]
    assert stages == [("b", "inspect"), ("b", "fetch"), ("b", "move"), ("a", "inspect"), ("a", "fetch"),
                      ("c", "inspect"), ("c", "fetch")]
    assert all(each["s"] >= 0 for each in several.timing_line()["stages"])
