"""The client's `hold_restart` in repos.toml, run as written: busy only while a call's worker runs."""
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import pytest

REPOS = Path(__file__).resolve().parents[2] / "repos.toml"
WORKER_MODULE = "backend.voice_call.worker"
# Long enough for pgrep to see the process, short enough not to slow the suite.
RUN_S = 5
STARTED_S = 0.5


def _hold_restart() -> list[str]:
    """The client's hold command as repos.toml declares it."""
    entries = tomllib.loads(REPOS.read_text(encoding="utf-8"))["repo"]
    return next(entry["hold_restart"] for entry in entries if entry["name"] == "claude-pwa-client")


def _busy() -> bool:
    return subprocess.run(_hold_restart(), capture_output=True).returncode == 0


@pytest.fixture
def worker_package(tmp_path: Path) -> Path:
    """A folder holding a `backend.voice_call.worker` module that only waits."""
    package = tmp_path / "backend" / "voice_call"
    package.mkdir(parents=True)
    (tmp_path / "backend" / "__init__.py").write_text("")
    (package / "__init__.py").write_text("")
    (package / "worker.py").write_text(f"import time\ntime.sleep({RUN_S})\n")
    return tmp_path


def test_a_shell_that_mentions_the_worker_is_not_a_call() -> None:
    shell = subprocess.Popen(["sh", "-c", f"sleep {RUN_S}; true -m {WORKER_MODULE}"])
    try:
        time.sleep(STARTED_S)
        assert not _busy()
    finally:
        shell.kill()
        shell.wait()


def test_a_running_worker_is_a_call(worker_package: Path) -> None:
    worker = subprocess.Popen([sys.executable, "-m", WORKER_MODULE], cwd=worker_package)
    try:
        time.sleep(STARTED_S)
        assert _busy()
    finally:
        worker.kill()
        worker.wait()
    assert not _busy()
