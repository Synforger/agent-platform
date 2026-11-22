"""Cutting the services' logs: which logs are cut, how the earlier pieces move, and that an update run does it."""
import plistlib
from pathlib import Path

import pytest

from agent_platform.build import build
from agent_platform.core.manifest import Manifest, ServiceEntry
from agent_platform.core.platform import Platform
from agent_platform.update import log_rotation, update

LABEL = "com.example.tool"


@pytest.fixture
def platform(tmp_path: Path) -> Platform:
    """A platform whose user's LaunchAgents folder exists."""
    made = Platform(root=tmp_path / "root", home=tmp_path / "home")
    made.in_home("Library/LaunchAgents").mkdir(parents=True)
    return made


def service_manifest(platform: Platform) -> Manifest:
    """A manifest with one service logging to `state/tool/serve.out|err`, its plist installed as the cutover does."""
    service = ServiceEntry(label=LABEL, tool="tool", working_directory="{root}", program=("/bin/true",),
                           logs="{root}/state/tool/serve", keep_alive=True)
    manifest = Manifest(folders=(), roles=("state",), envs="envs", repos=(), services=(service,))
    staged = build.stage_service(service, manifest, platform, "uv")
    platform.in_home(f"Library/LaunchAgents/{LABEL}.plist").write_bytes(staged.read_bytes())
    (platform.root / "state" / "tool").mkdir(parents=True, exist_ok=True)
    return manifest


def test_a_log_under_the_size_is_left_as_it_is(tmp_path: Path) -> None:
    log = tmp_path / "serve.err"
    log.write_bytes(b"x" * 99)
    assert not log_rotation.rotate(log, max_bytes=100, kept_pieces=3)
    assert log.read_bytes() == b"x" * 99
    assert not log_rotation.piece(log, 1).exists()


def test_a_log_at_the_size_is_copied_to_the_first_piece_and_emptied_in_place(tmp_path: Path) -> None:
    log = tmp_path / "serve.err"
    log.write_bytes(b"x" * 100)
    inode = log.stat().st_ino
    assert log_rotation.rotate(log, max_bytes=100, kept_pieces=3)
    assert log_rotation.piece(log, 1).read_bytes() == b"x" * 100
    assert log.read_bytes() == b""
    assert log.stat().st_ino == inode, "the file launchd holds open is emptied, not replaced"


def test_earlier_pieces_move_up_and_the_one_past_the_kept_count_is_dropped(tmp_path: Path) -> None:
    log = tmp_path / "serve.err"
    for number, text in ((1, b"one"), (2, b"two"), (3, b"three")):
        log_rotation.piece(log, number).write_bytes(text)
    log.write_bytes(b"now" * 50)
    assert log_rotation.rotate(log, max_bytes=100, kept_pieces=3)
    assert [log_rotation.piece(log, number).read_bytes() for number in (1, 2, 3)] == [b"now" * 50, b"one", b"two"]
    assert not log_rotation.piece(log, 4).exists()


@pytest.mark.parametrize("mode", [0o600, 0o640])
def test_the_first_piece_has_the_permissions_of_its_log(tmp_path: Path, mode: int) -> None:
    log = tmp_path / "serve.err"
    log.write_bytes(b"x" * 100)
    log.chmod(mode)
    assert log_rotation.rotate(log, max_bytes=100, kept_pieces=3)
    assert log_rotation.piece(log, 1).stat().st_mode & 0o777 == mode


def test_the_logs_are_read_from_the_installed_plist_once_each(tmp_path: Path) -> None:
    plist = tmp_path / "job.plist"
    plist.write_bytes(plistlib.dumps({"Label": LABEL, "StandardOutPath": "/x/serve.log", "StandardErrorPath": "/x/serve.log"}))
    assert log_rotation.installed_logs(plist) == [Path("/x/serve.log")]
    assert log_rotation.installed_logs(tmp_path / "missing.plist") == []
    (tmp_path / "broken.plist").write_text("not a plist")
    assert log_rotation.installed_logs(tmp_path / "broken.plist") == []


def test_the_logs_of_a_declared_service_past_the_size_are_cut(platform: Platform,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = service_manifest(platform)
    monkeypatch.setattr(log_rotation, "MAX_LOG_BYTES", 10)
    big, small = platform.root / "state/tool/serve.err", platform.root / "state/tool/serve.out"
    big.write_bytes(b"e" * 10)
    small.write_bytes(b"o" * 9)
    lines, failures = log_rotation.rotate_logs(manifest, platform)
    assert (lines, failures) == ([f"rotate  {big}"], 0)
    assert big.read_bytes() == b"" and small.read_bytes() == b"o" * 9


def test_an_update_run_cuts_the_logs_after_its_other_work(platform: Platform, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = service_manifest(platform)
    monkeypatch.setattr(log_rotation, "MAX_LOG_BYTES", 10)
    log = platform.root / "state/tool/serve.err"
    log.write_bytes(b"e" * 10)
    lines, failures = update.update(manifest, platform, launchctl="false", gh="false")
    assert (lines, failures) == ([f"rotate  {log}"], 0)
    assert log_rotation.piece(log, 1).read_bytes() == b"e" * 10
