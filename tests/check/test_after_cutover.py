"""What check names once a made-up machine is switched over: untrusted moved checkouts and services that are down."""
import dataclasses
import json
import sys
from pathlib import Path

import pytest

from agent_platform.build import build
from agent_platform.check import check
from agent_platform.core.manifest import load
from agent_platform.core.platform import Platform
from agent_platform.cutover import cutover
from agent_platform.update import record as update_record

PERSON = """
claude_config_dirs = ["~/.claude", "~/.claude-work"]

[[move]]
from = "~/body"
to = "agents/body"
"""

FAKE_LAUNCHCTL = """#!{python}
import sys
from pathlib import Path

shown = Path({shown!r}) / sys.argv[-1].rsplit("/", 1)[-1]
if not shown.exists():
    sys.exit(113)
print(shown.read_text().replace("@launcher@", {launcher!r}))
"""

THROUGH_LAUNCHER = "\tprogram = @launcher@\n"
RUNNING = f"\tstate = running\n{THROUGH_LAUNCHER}\truns = 1\n\tpid = 42\n\tlast exit code = (never exited)\n"


def _launchd(state: str, runs: int, last_exit: str) -> str:
    """What `launchctl print` shows of a service, with a nested block that must not be read as the service's state."""
    return (f"gui/501/x = {{\n\tstate = {state}\n{THROUGH_LAUNCHER}\tendpoints = {{\n\t\tstate = active\n\t}}\n"
            f"\truns = {runs}\n\tlast exit code = {last_exit}\n}}\n")


@pytest.fixture()
def switched(made_up: tuple[Path, Platform]) -> tuple[object, Platform, Path]:
    """A platform whose record says the body moved and both services started, and a launchctl that shows them."""
    manifest_dir, platform = made_up
    (platform.root / "config/platform/cutover.toml").write_text(PERSON)
    (platform.root / "state/platform").mkdir(parents=True)
    done = ["move:~/body", "start:com.example.tool", "start:com.example.weekly"]
    (platform.root / "state/platform/cutover.json").write_text(
        json.dumps([{"id": step, "kind": step.split(":")[0], "undo": {}} for step in done]))
    shown = platform.home.parent / "shown"
    shown.mkdir()
    (shown / "com.example.tool").write_text(RUNNING)
    (shown / "com.example.weekly").write_text(_launchd("not running", 3, "0"))
    fake = platform.home.parent / "launchctl"
    fake.write_text(FAKE_LAUNCHCTL.format(python=sys.executable, shown=str(shown),
                                          launcher=str(platform.launcher_path())))
    fake.chmod(0o755)
    return load(manifest_dir, platform.root / "config/platform"), platform, fake


def _claude_state(path: Path, trusted: list[Path]) -> None:
    """A Claude Code state file that trusts the given folders."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"projects": {str(folder): {"hasTrustDialogAccepted": True} for folder in trusted}}))


def _problems(switched: tuple[object, Platform, Path]) -> list[str]:
    """What the two checks added for a switched-over machine name."""
    manifest, platform, fake = switched
    return check._trust(platform) + check._services(manifest, platform, str(fake))


def test_a_switched_machine_with_everything_up_and_trusted_is_clean(switched: tuple[object, Platform, Path]) -> None:
    _, platform, _ = switched
    _claude_state(platform.home / ".claude.json", [platform.home / "body", platform.root / "agents/body"])

    assert _problems(switched) == []


def test_a_moved_checkout_that_lost_its_trust_is_named_for_each_config_folder(
        switched: tuple[object, Platform, Path]) -> None:
    _, platform, _ = switched
    home, new = platform.home, platform.root / "agents/body"
    _claude_state(home / ".claude.json", [home / "body"])
    _claude_state(home / ".claude-work/.claude.json", [home / "body"])

    assert _problems(switched) == [
        f"claude does not trust {new} in ~/.claude (it trusted {home / 'body'}): "
        "a session started there stops at the trust question",
        f"claude does not trust {new} in ~/.claude-work (it trusted {home / 'body'}): "
        "a session started there stops at the trust question"]


def test_trust_through_a_folder_above_counts_and_an_untrusted_old_path_is_not_named(
        switched: tuple[object, Platform, Path]) -> None:
    _, platform, _ = switched
    _claude_state(platform.home / ".claude.json", [platform.home / "body", platform.root])
    _claude_state(platform.home / ".claude-work/.claude.json", [])

    assert _problems(switched) == []


def test_nothing_is_named_before_the_cutover_moved_or_started_anything(switched: tuple[object, Platform, Path]) -> None:
    _, platform, _ = switched
    _claude_state(platform.home / ".claude.json", [platform.home / "body"])
    (platform.home.parent / "shown/com.example.tool").unlink()
    (platform.root / "state/platform/cutover.json").write_text("[]")

    assert _problems(switched) == []


@pytest.mark.parametrize(("shown", "problem"), [
    (None, "service not loaded: com.example.tool"),
    (_launchd("spawn scheduled", 7477, "1"), "service not running: com.example.tool "
     "(state spawn scheduled, last exit 1; see {root}/state/tool/logs/serve.err)"),
    (_launchd("running", 7477, "1"), "service keeps restarting: com.example.tool "
     "(7477 starts, last exit 1; see {root}/state/tool/logs/serve.err)"),
])
def test_a_resident_service_that_is_down_or_keeps_failing_is_named(
        switched: tuple[object, Platform, Path], shown: str | None, problem: str) -> None:
    _, platform, _ = switched
    tool = platform.home.parent / "shown/com.example.tool"
    tool.unlink()
    if shown is not None:
        tool.write_text(shown)

    assert _problems(switched) == [problem.format(root=platform.root)]


def test_a_service_restarted_on_purpose_is_not_named(switched: tuple[object, Platform, Path]) -> None:
    _, platform, _ = switched
    # A kickstart -k leaves a signal and no exit code, as launchd shows a service it killed and started again.
    (platform.home.parent / "shown/com.example.tool").write_text(
        f"gui/501/x = {{\n\tstate = running\n{THROUGH_LAUNCHER}\truns = 2\n\tlast terminating signal = Killed: 9\n}}\n")

    assert _problems(switched) == []


def test_a_service_started_without_the_launcher_is_named(switched: tuple[object, Platform, Path]) -> None:
    _, platform, _ = switched
    (platform.home.parent / "shown/com.example.tool").write_text(RUNNING.replace("@launcher@", "/envs/tool/bin/tool"))

    assert _problems(switched) == [
        "service not started through the launcher: com.example.tool "
        "(macOS asks for permissions in the name of /envs/tool/bin/tool; platform build, then bootout and bootstrap it)"]


def test_a_service_whose_reload_waits_for_a_person_is_left_to_that_line(
        switched: tuple[object, Platform, Path]) -> None:
    _, platform, _ = switched
    (platform.home.parent / "shown/com.example.tool").write_text(RUNNING.replace("@launcher@", "/envs/tool/bin/tool"))
    update_record.save(platform, {"services": {"com.example.tool": {
        "state": "waiting", "reason": "name", "from": "/envs/tool/bin/tool", "to": str(platform.launcher_path()),
        "since": "2026-01-01T00:00:00+00:00"}}})

    assert _problems(switched) == []


@pytest.fixture()
def staged(switched: tuple[object, Platform, Path]) -> tuple[object, Platform]:
    """The switched machine with its entry points staged and installed where the build put them."""
    manifest, platform, _ = switched
    build.build(manifest, platform, envs=False)
    for link in json.loads((platform.staged_dir() / "links.json").read_text()):
        Path(link["at"]).parent.mkdir(parents=True, exist_ok=True)
        Path(link["at"]).symlink_to(link["to"])
    command = platform.home / ".local/bin/tool"
    command.write_bytes((platform.staged_dir() / "bin/tool").read_bytes())
    return manifest, platform


def test_entry_points_installed_as_staged_are_clean(staged: tuple[object, Platform]) -> None:
    manifest, platform = staged

    assert check._entry_points(manifest, platform) == []


def test_an_entry_point_left_at_the_old_place_or_missing_is_named(staged: tuple[object, Platform]) -> None:
    manifest, platform = staged
    home, root = platform.home, platform.root
    (home / ".local/bin/linked").unlink()
    (home / ".local/bin/linked").symlink_to(home / "old-clone/bin/tool")
    (home / ".git-hooks/body").unlink()
    (home / ".local/bin/tool").write_text("#!/bin/sh\nexec old tool\n")

    assert check._entry_points(manifest, platform) == [
        f"entry point not installed: {home / '.local/bin/linked'} leads to {home / 'old-clone/bin/tool'}, "
        f"want {root / 'tools/tool/bin/tool'}",
        f"entry point not installed: {home / '.git-hooks/body'} leads to nothing, want {root / 'agents/body/hooks'}",
        f"entry point not installed: {home / '.local/bin/tool'} differs from {platform.staged_dir() / 'bin/tool'}"]


def test_entry_points_are_not_named_before_a_switch_over(staged: tuple[object, Platform]) -> None:
    manifest, platform = staged
    (platform.home / ".local/bin/linked").unlink()
    (platform.root / "state/platform/cutover.json").write_text("[]")

    assert check._entry_points(manifest, platform) == []


def _without_launcher(manifest: object, label: str) -> object:
    """The manifest with one service declaring `launcher = false`."""
    services = tuple(dataclasses.replace(service, launcher=False) if service.label == label else service
                     for service in manifest.services)
    return dataclasses.replace(manifest, services=services)


def test_a_service_declaring_no_launcher_and_started_directly_is_clean(switched: tuple[object, Platform, Path]) -> None:
    manifest, platform, fake = switched
    (platform.home.parent / "shown/com.example.tool").write_text(RUNNING.replace("@launcher@", "/envs/tool/bin/tool"))

    assert check._services(_without_launcher(manifest, "com.example.tool"), platform, str(fake)) == []


def test_a_service_declaring_no_launcher_but_started_through_it_is_named(
        switched: tuple[object, Platform, Path]) -> None:
    manifest, platform, fake = switched

    assert check._services(_without_launcher(manifest, "com.example.tool"), platform, str(fake)) == [
        "service started through the launcher although it declares launcher = false: com.example.tool "
        "(its own permissions do not apply; platform build, then bootout and bootstrap it)"]


def test_a_service_declared_after_the_cutover_and_never_installed_is_named(
        switched: tuple[object, Platform, Path]) -> None:
    # A service added to services.toml after the switch-over is none of the cutover's started ones.
    manifest, platform, fake = switched
    added = dataclasses.replace(manifest.services[0], label="com.example.added")
    manifest = dataclasses.replace(manifest, services=manifest.services + (added,))

    assert check._services(manifest, platform, str(fake)) == [
        "service declared but never installed: com.example.added "
        "(`platform reload com.example.added` in front of the Mac installs and starts it)"]

    _install(platform, "com.example.added")
    (platform.home.parent / "shown/com.example.added").write_text(RUNNING)
    assert check._services(manifest, platform, str(fake)) == []


def _install(platform: Platform, label: str) -> None:
    """Put a plist for the label into LaunchAgents."""
    installed = platform.in_home(f"Library/LaunchAgents/{label}.plist")
    installed.parent.mkdir(parents=True, exist_ok=True)
    installed.write_text("")


@pytest.mark.parametrize(("shown", "problem"), [
    (None, "service not loaded: com.example.added"),
    (_launchd("spawn scheduled", 7, "1"), "service not running: com.example.added "
     "(state spawn scheduled, last exit 1; see {root}/state/tool/logs/serve.err)"),
    (_launchd("running", 7, "1"), "service keeps restarting: com.example.added "
     "(7 starts, last exit 1; see {root}/state/tool/logs/serve.err)"),
])
def test_a_service_installed_outside_the_cutover_that_is_down_is_named(
        switched: tuple[object, Platform, Path], shown: str | None, problem: str) -> None:
    manifest, platform, fake = switched
    added = dataclasses.replace(manifest.services[0], label="com.example.added")
    manifest = dataclasses.replace(manifest, services=manifest.services + (added,))
    _install(platform, "com.example.added")
    if shown is not None:
        (platform.home.parent / "shown/com.example.added").write_text(shown)

    assert check._services(manifest, platform, str(fake)) == [problem.format(root=platform.root)]
    (platform.home.parent / "shown/com.example.added").unlink(missing_ok=True)
    assert check._services(_stopped(manifest, "com.example.added"), platform, str(fake)) == []


def test_an_installed_service_is_not_looked_at_before_a_switch_over(switched: tuple[object, Platform, Path]) -> None:
    manifest, platform, fake = switched
    (platform.root / "state/platform/cutover.json").write_text("[]")
    _install(platform, "com.example.tool")
    (fake.parent / "shown/com.example.tool").unlink()

    assert check._services(manifest, platform, str(fake)) == []


def _stopped(manifest, label: str):
    """The manifest with one service declared stopped."""
    services = tuple(dataclasses.replace(service, stopped="waiting for the fix") if service.label == label else service
                     for service in manifest.services)
    return dataclasses.replace(manifest, services=services)


def test_a_service_stopped_on_purpose_is_a_note_and_not_a_problem(switched: tuple[object, Platform, Path]) -> None:
    manifest, platform, fake = switched
    (fake.parent / "shown/com.example.tool").unlink()
    stopped = _stopped(manifest, "com.example.tool")
    assert check._services(stopped, platform, str(fake)) == []
    assert "service stopped on purpose: com.example.tool (waiting for the fix; do not load it)" in check.update_notes(
        stopped, platform)


def test_a_service_stopped_on_purpose_that_came_back_is_a_problem(switched: tuple[object, Platform, Path]) -> None:
    manifest, platform, fake = switched
    [problem] = check._services(_stopped(manifest, "com.example.tool"), platform, str(fake))
    assert problem.startswith("service loaded though declared stopped: com.example.tool (waiting for the fix; ")
    assert "launchctl bootout" in problem


def test_a_cutover_does_not_start_a_service_stopped_on_purpose(switched: tuple[object, Platform, Path]) -> None:
    manifest, platform, _ = switched
    ids = [step.id for step in cutover.plan(_stopped(manifest, "com.example.tool"), platform)]
    assert "stop:com.example.tool" in ids and "start:com.example.tool" not in ids


def test_a_stop_without_a_reason_is_refused(tmp_path: Path) -> None:
    (tmp_path / "layout.toml").write_text('folders = []\nroles = []\nenvs = "envs"\n')
    (tmp_path / "services.toml").write_text('[[service]]\nlabel = "com.example.a"\ntool = "a"\n'
                                            'working_directory = "{root}"\nprogram = ["true"]\nlogs = "{root}/a"\n'
                                            'keep_alive = true\nstopped = " "\n')
    with pytest.raises(ValueError, match="stopped needs a reason"):
        load(tmp_path)
