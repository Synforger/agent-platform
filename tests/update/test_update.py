"""`platform update` against a made-up remote and a made-up launchctl: what moves, what runs, what waits."""
import json
import subprocess
from pathlib import Path

import pytest

from agent_platform.core.manifest import Manifest, RepoEntry, ServiceEntry
from agent_platform.core.platform import Platform
from agent_platform.update import update
from conftest import git, remote

# Logs every call; `print` answers running with pid 42, or not running while the `down` file exists.
LAUNCHCTL = """#!/bin/sh
echo "$@" >> "{log}"
if [ "$1" = print ]; then
  if [ -e "{down}" ]; then printf '\\tstate = not running\\n'; else printf '\\tstate = running\\n\\tpid = 42\\n'; fi
fi
exit 0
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
        self.log = tmp_path / "launchctl.log"
        self.launchctl = tmp_path / "launchctl"
        self.launchctl.write_text(LAUNCHCTL.format(log=self.log, down=self.down))
        self.launchctl.chmod(0o755)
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
        return update.update(self.manifest, self.platform, launchctl=str(self.launchctl))

    def record(self) -> dict:
        """What the update left for the tool in state/platform/update.json."""
        return json.loads((self.platform.root / update.RECORD_FILE).read_text())["tool"]

    def restarts(self) -> list[str]:
        """The kickstart calls the made-up launchctl received."""
        calls = self.log.read_text().splitlines() if self.log.exists() else []
        return [call for call in calls if call.startswith("kickstart")]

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
    return Made(tmp_path)


def test_nothing_new_does_nothing_and_says_nothing(made: Made) -> None:
    assert made.run() == ([], 0)
    assert made.record()["owed"] == []
    assert not made.built.exists()


def test_a_backend_change_is_pulled_built_and_restarts_only_the_resident_service(made: Made) -> None:
    made.push({"backend/app.py": "a = 2\n"})
    lines, failures = made.run()
    assert failures == 0
    assert made.head(made.checkout) == made.head(made.upstream)
    assert made.built.read_text() == "built\n"
    assert len(made.restarts()) == 1 and made.restarts()[0].endswith("/com.example.tool")
    assert lines[-1] == "restart com.example.tool"


def test_a_change_outside_the_restart_paths_is_built_without_a_restart(made: Made) -> None:
    made.push({"docs/use.md": "use it\n"})
    made.run()
    assert made.built.read_text() == "built\n"
    assert made.restarts() == []


def test_a_restart_waits_while_the_tool_is_busy_and_happens_on_a_later_run(made: Made) -> None:
    made.busy.touch()
    made.push({"backend/app.py": "a = 3\n"})
    lines, failures = made.run()
    assert failures == 0 and lines[-1].startswith("held")
    assert made.record()["owed"] == ["restart"]
    assert made.restarts() == []
    made.busy.unlink()
    assert made.run() == (["restart com.example.tool"], 0)
    assert made.record()["owed"] == []


def test_a_failed_build_is_counted_kept_and_done_again_on_the_next_run(made: Made) -> None:
    made.broken.touch()
    made.push({"backend/app.py": "a = 4\n"})
    lines, failures = made.run()
    assert failures == 1 and lines[-1].startswith("failed  tools/tool: prepare tool")
    assert made.record()["owed"] == ["prepare", "restart"] and made.record()["error"]
    made.broken.unlink()
    assert made.run()[1] == 0
    assert made.built.read_text() == "built\n" and len(made.restarts()) == 1
    assert made.record() | {"checked_at": ""} == {"owed": [], "error": None, "fetch_failures": 0, "checked_at": ""}


def test_a_service_that_does_not_come_back_is_a_failure(made: Made) -> None:
    made.down.touch()
    made.push({"backend/app.py": "a = 5\n"})
    lines, failures = made.run()
    assert failures == 1 and "not running" in lines[-1]
    assert made.record()["owed"] == ["restart"]


def test_a_checkout_with_local_changes_or_on_another_branch_is_left_alone(made: Made) -> None:
    made.push({"backend/app.py": "a = 6\n"})
    before = made.head(made.checkout)
    (made.checkout / "backend/app.py").write_text("edited here\n")
    assert made.run() == (["skip    tools/tool: local changes"], 0)
    git("checkout", "-q", "--", ".", cwd=made.checkout)
    git("checkout", "-q", "-b", "feature/x", cwd=made.checkout)
    assert made.run() == (["skip    tools/tool: on feature/x, not develop"], 0)
    assert made.head(made.checkout) == before


def test_a_fetch_that_fails_is_a_failure_only_after_three_runs_in_a_row(made: Made) -> None:
    git("remote", "set-url", "origin", str(made.checkout.parent / "nowhere.git"), cwd=made.checkout)
    for run in range(1, update.FETCH_FAILURES_ALLOWED):
        lines, failures = made.run()
        assert failures == 0 and lines[0].endswith("(tried again next run)")
        assert made.record()["fetch_failures"] == run
    lines, failures = made.run()
    assert failures == 1 and lines[0].endswith(f"({update.FETCH_FAILURES_ALLOWED} runs in a row)")
    git("remote", "set-url", "origin", made.url, cwd=made.checkout)
    assert made.run() == ([], 0)
    assert made.record()["fetch_failures"] == 0
