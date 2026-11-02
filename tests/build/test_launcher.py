"""The launcher launchd starts services through: how it runs a child, and when `platform build` compiles it again."""
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agent_platform.build import build
from agent_platform.core.platform import Platform

EXIT_CANNOT_START = 127
START_WAIT_S = 10.0
LOOK_INTERVAL_S = 0.05


@pytest.fixture()
def platform(tmp_path: Path) -> Platform:
    """A platform root with the launcher built in it."""
    made = Platform(root=tmp_path / "root", home=tmp_path / "home")
    build.build_launcher(made)
    return made


def _start_child(platform: Platform, code: str, ready: Path) -> subprocess.Popen:
    """Start a Python child through the launcher and return once its code has written the ready file."""
    process = subprocess.Popen([str(platform.launcher_path()), sys.executable, "-c", code, str(ready)])
    deadline = time.monotonic() + START_WAIT_S
    while not ready.exists():
        assert time.monotonic() < deadline, "the child did not start"
        time.sleep(LOOK_INTERVAL_S)
    return process


def test_the_child_gets_the_arguments_and_its_exit_code_comes_back(platform: Platform, tmp_path: Path) -> None:
    done = subprocess.run([str(platform.launcher_path()), sys.executable, "-c",
                           "import sys; print(sys.argv[1:]); sys.exit(7)", "one", "two words"],
                          capture_output=True, text=True, cwd=tmp_path)

    assert done.returncode == 7
    assert done.stdout.strip() == "['one', 'two words']"


def test_it_stays_the_parent_because_macos_names_the_process_launchd_started(platform: Platform, tmp_path: Path) -> None:
    code = "import os, sys; open(sys.argv[1], 'w').write(str(os.getppid()))"
    ready = tmp_path / "parent"
    process = _start_child(platform, code, ready)
    process.wait()

    assert ready.read_text() == str(process.pid)


@pytest.mark.parametrize("sent", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_a_signal_to_the_launcher_reaches_the_child(platform: Platform, tmp_path: Path, sent: signal.Signals) -> None:
    ready = tmp_path / "ready"
    code = ("import signal, sys, time\n"
            f"signal.signal({int(sent)}, lambda number, frame: sys.exit(40))\n"
            "open(sys.argv[1], 'w').close()\n"
            "time.sleep(60)\n")
    process = _start_child(platform, code, ready)
    process.send_signal(sent)

    assert process.wait(timeout=START_WAIT_S) == 40


def test_a_child_killed_by_a_signal_looks_the_same_to_launchd(platform: Platform, tmp_path: Path) -> None:
    ready = tmp_path / "pid"
    code = "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(60)"
    process = _start_child(platform, code, ready)
    while not ready.read_text():
        time.sleep(LOOK_INTERVAL_S)
    subprocess.run(["kill", "-KILL", ready.read_text()], check=True)

    assert process.wait(timeout=START_WAIT_S) == -signal.SIGKILL


def test_a_program_that_cannot_start_is_said_and_exits_127(platform: Platform, tmp_path: Path) -> None:
    done = subprocess.run([str(platform.launcher_path()), str(tmp_path / "missing")], capture_output=True, text=True)

    assert done.returncode == EXIT_CANNOT_START
    assert "cannot start" in done.stderr


def test_no_program_is_refused(platform: Platform) -> None:
    assert subprocess.run([str(platform.launcher_path())], capture_output=True).returncode == EXIT_CANNOT_START


def test_it_is_signed_under_the_name_macos_shows(platform: Platform) -> None:
    shown = subprocess.run(["codesign", "-dv", str(platform.launcher_path())], capture_output=True, text=True).stderr

    assert f"Identifier={build.LAUNCHER_IDENTIFIER}" in shown


def test_the_same_source_leaves_the_binary_alone(platform: Platform) -> None:
    built = platform.launcher_path().stat()

    assert build.build_launcher(platform) == [f"present {platform.launcher_path().relative_to(platform.root)}"]
    assert platform.launcher_path().stat().st_mtime_ns == built.st_mtime_ns


def test_another_source_or_a_lost_binary_builds_it_again(platform: Platform) -> None:
    shown = platform.launcher_path().relative_to(platform.root)
    record = platform.launcher_path().with_name(f"{platform.launcher_path().name}.source-sha256")
    record.write_text("another source\n")
    assert build.build_launcher(platform) == [f"built   {shown}"]

    platform.launcher_path().unlink()
    assert build.build_launcher(platform) == [f"built   {shown}"]


def test_no_compiler_is_said_by_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(build.shutil, "which", lambda name: None)

    with pytest.raises(build.BuildError, match="clang not found"):
        build.build_launcher(Platform(root=tmp_path / "root", home=tmp_path / "home"))
