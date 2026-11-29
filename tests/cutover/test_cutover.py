"""Switch a made-up home over to a made-up platform, back again, and resume a cutover that stopped."""
import dataclasses
import fcntl
import json
import os
import sys
from pathlib import Path

import pytest

from agent_platform import __main__ as command
from agent_platform.build import build
from agent_platform.cutover import cutover
from agent_platform.core.manifest import load
from agent_platform.core.platform import Platform
from agent_platform.update import record as update_record
from agent_platform.update.lock import LOCK_FILE

from conftest import git

PERSON = """
claude_config_dirs = ["~/.claude"]

[[move]]
from = "~/body"
to = "agents/body"
link_back = true

[[copy]]
from = "~/old-state/data"
to = "state/tool/data"

[[copy]]
from = "~/body/CLAUDE.md"
to = "state/tool/body-notes.md"

[[rewrite]]
file = "state/tool/data/bindings.json"
replace = [["{key:{home}/body}", "{key:{root}/agents/body}"]]

[[rewrite]]
file = "~/.zshrc"
replace = [["cd ~/body", "cd {root}/agents/body"]]

[[append]]
file = "~/.zshrc"
text = "export AGENT_PLATFORM_ROOT={root}"

[[run]]
name = "settings"
command = "test ! -e {root}/state/refuse && echo applied > {root}/state/settings.txt"
undo = "rm -f {root}/state/settings.txt"
"""

FAKE_LAUNCHCTL = """#!{python}
import sys
from pathlib import Path

loaded = Path({loaded!r})
verb, target = sys.argv[1], sys.argv[-1]
if verb != "print":
    with open({log!r}, "a") as log:
        log.write(" ".join(sys.argv[1:]) + "\\n")
label = Path(target).stem if verb == "bootstrap" else target.rsplit("/", 1)[-1]
entry = loaded / label
if verb == "bootout":
    if not entry.exists():
        sys.exit(3)
    entry.write_text(str({linger_looks}))
elif verb == "bootstrap":
    if entry.exists() or (loaded / "refuse").exists():
        sys.exit(5)
    entry.write_text("running")
elif verb == "print":
    if not entry.exists():
        sys.exit(113)
    state = entry.read_text()
    if state == "0":
        entry.unlink()
        sys.exit(113)
    if state.isdigit():
        entry.write_text(str(int(state) - 1))
"""


def _fake_launchctl(home: Path, *, loaded: tuple[str, ...] = (), linger_looks: int = 0) -> Path:
    """A launchctl that keeps which services are loaded, like launchd answers it.

    A booted-out service stays loaded for `linger_looks` more looks with `print`, and bootstrap refuses a label
    still loaded with exit 5, as launchd does while a service with open terminals is stopping. Every call but
    `print` is written to <home's parent>/launchctl.log.
    """
    state = home.parent / "launchd"
    state.mkdir()
    for label in loaded:
        (state / label).write_text("running")
    fake = home.parent / "launchctl"
    fake.write_text(FAKE_LAUNCHCTL.format(python=sys.executable, loaded=str(state),
                                          log=str(home.parent / "launchctl.log"), linger_looks=linger_looks))
    fake.chmod(0o755)
    return fake


@pytest.fixture()
def switched(made_up: tuple[Path, Platform]) -> tuple[Platform, object, Path]:
    """A built platform and a home holding what the person's cutover moves, copies and rewrites."""
    manifest_dir, platform = made_up
    home = platform.home
    body = home / "body"
    (body / "projects/x").mkdir(parents=True)
    (body / "CLAUDE.md").write_text("body\n")
    git("init", "-q", cwd=body)
    projects = home / ".claude/projects"
    old_key = cutover.claude_key(body)
    for name in (old_key, old_key + "-projects-x", "-elsewhere"):
        (projects / name).mkdir(parents=True)
        (projects / name / "s.jsonl").write_text("{}\n")
    _write_claude_state(home, {str(body): {"hasTrustDialogAccepted": True, "allowedTools": ["Bash"]},
                               str(body / "projects/x"): {"hasTrustDialogAccepted": True},
                               "/elsewhere": {"hasTrustDialogAccepted": False}})
    (home / "old-state/data").mkdir(parents=True)
    (home / "old-state/data/bindings.json").write_text(json.dumps({"jsonl_path": f"{projects}/{old_key}/s.jsonl"}))
    (home / ".zshrc").write_text("alias body='cd ~/body && ./start'\n")
    (home / ".local/bin").mkdir(parents=True)
    (home / ".local/bin/tool").write_text("old tool\n")
    (platform.root / "config/platform/cutover.toml").write_text(PERSON)
    manifest = load(manifest_dir, platform.root / "config/platform")
    build.build(manifest, platform, envs=False)
    return platform, manifest, _fake_launchctl(home)


def _write_claude_state(home: Path, projects: dict) -> None:
    """Claude Code's state file of the default config folder, written the way the cutover writes it."""
    (home / ".claude.json").write_text(json.dumps({"numStartups": 3, "projects": projects}, indent=2) + "\n")


def _claude_projects(home: Path) -> dict:
    """The projects in Claude Code's state file of the default config folder."""
    return json.loads((home / ".claude.json").read_text())["projects"]


def _snapshot(path: Path) -> dict[str, str]:
    """Every file, link and folder under `path`, with its content or target."""
    seen = {}
    for item in sorted(path.rglob("*")):
        relative = str(item.relative_to(path))
        if item.is_symlink():
            seen[relative] = "-> " + os.readlink(item)
        elif item.is_file():
            seen[relative] = item.read_text(errors="replace")
        else:
            seen[relative] = "folder"
    return seen


def test_cutover_switches_everything_and_rollback_restores_the_home(switched: tuple[Platform, object, Path]) -> None:
    platform, manifest, fake = switched
    home = platform.home
    before = _snapshot(home)
    old_key, new_key = cutover.claude_key(home / "body"), cutover.claude_key(platform.root / "agents/body")

    cutover.cutover(manifest, platform, launchctl=str(fake))

    assert (platform.root / "agents/body/CLAUDE.md").read_text() == "body\n"
    assert (platform.root / "state/tool/body-notes.md").read_text() == "body\n"
    assert (home / "body").is_symlink() and (home / "body").resolve() == (platform.root / "agents/body").resolve()
    projects = sorted(p.name for p in (home / ".claude/projects").iterdir())
    assert projects == sorted(["-elsewhere", new_key, new_key + "-projects-x"])
    bindings = json.loads((platform.root / "state/tool/data/bindings.json").read_text())
    assert bindings["jsonl_path"].endswith(f"/{new_key}/s.jsonl")
    assert f"cd {platform.root}/agents/body" in (home / ".zshrc").read_text()
    assert (home / ".zshrc").read_text().endswith(f"export AGENT_PLATFORM_ROOT={platform.root}\n")
    assert os.readlink(home / ".local/bin/linked") == str(platform.root / "tools/tool/bin/tool")
    assert (home / "Library/LaunchAgents/com.example.tool.plist").is_file()
    assert str(platform.root / "envs/tool/bin/tool") in (home / ".local/bin/tool").read_text()
    assert (platform.root / "state/settings.txt").read_text() == "applied\n"
    calls = (home.parent / "launchctl.log").read_text().splitlines()
    assert calls[0].startswith("bootout") and calls[-1].startswith("bootstrap")

    cutover.rollback(manifest, platform, launchctl=str(fake))

    assert _snapshot(home) == before
    assert not (platform.root / "agents/body").exists()
    assert not (platform.root / "state/tool/data").exists()
    assert not (platform.root / "state/settings.txt").exists()
    assert sorted(p.name for p in (home / ".claude/projects").iterdir()) == sorted(["-elsewhere", old_key, old_key + "-projects-x"])


def test_a_moved_checkout_keeps_what_claude_code_knew_about_it(switched: tuple[Platform, object, Path]) -> None:
    platform, manifest, fake = switched
    home, new = platform.home, platform.root / "agents/body"

    cutover.cutover(manifest, platform, launchctl=str(fake))

    projects = _claude_projects(home)
    assert projects[str(new)] == {"hasTrustDialogAccepted": True, "allowedTools": ["Bash"]}
    assert projects[str(new / "projects/x")] == {"hasTrustDialogAccepted": True}
    assert projects[str(home / "body")]["hasTrustDialogAccepted"] is True
    assert str(platform.root / "elsewhere") not in projects

    cutover.rollback(manifest, platform, launchctl=str(fake))

    assert sorted(_claude_projects(home)) == sorted([str(home / "body"), str(home / "body/projects/x"), "/elsewhere"])


def test_a_checkout_trusted_through_a_folder_above_it_is_trusted_where_it_moves(
        switched: tuple[Platform, object, Path]) -> None:
    platform, manifest, fake = switched
    home, new = platform.home, platform.root / "agents/body"
    _write_claude_state(home, {str(home): {"hasTrustDialogAccepted": True}})

    cutover.cutover(manifest, platform, launchctl=str(fake))

    assert _claude_projects(home)[str(new)] == {"hasTrustDialogAccepted": True}

    cutover.rollback(manifest, platform, launchctl=str(fake))

    assert _claude_projects(home) == {str(home): {"hasTrustDialogAccepted": True}}


def test_an_entry_already_at_the_new_path_is_kept_and_only_its_trust_is_set_and_undone(
        switched: tuple[Platform, object, Path]) -> None:
    platform, manifest, fake = switched
    home, new = platform.home, platform.root / "agents/body"
    _write_claude_state(home, {str(home / "body"): {"hasTrustDialogAccepted": True},
                               str(new): {"hasTrustDialogAccepted": False, "lastSessionId": "s1"}})

    cutover.cutover(manifest, platform, launchctl=str(fake))

    assert _claude_projects(home)[str(new)] == {"hasTrustDialogAccepted": True, "lastSessionId": "s1"}

    cutover.rollback(manifest, platform, launchctl=str(fake))

    assert _claude_projects(home)[str(new)] == {"hasTrustDialogAccepted": False, "lastSessionId": "s1"}


def test_a_stopped_cutover_resumes_where_it_stopped(switched: tuple[Platform, object, Path]) -> None:
    platform, manifest, fake = switched
    (platform.root / "state/refuse").write_text("")

    with pytest.raises(cutover.CutoverError, match="run:settings"):
        cutover.cutover(manifest, platform, launchctl=str(fake))
    assert (platform.root / "agents/body").is_dir()

    (platform.root / "state/refuse").unlink()
    lines = cutover.cutover(manifest, platform, launchctl=str(fake))

    assert "done    move:~/body" in lines
    assert any(line.endswith("run:settings") and not line.startswith("done") for line in lines)
    assert (platform.root / "state/settings.txt").is_file()


def test_cutover_refuses_to_move_onto_something_already_there(switched: tuple[Platform, object, Path]) -> None:
    platform, manifest, fake = switched
    (platform.root / "agents/body").mkdir(parents=True)

    with pytest.raises(cutover.CutoverError, match="already exists"):
        cutover.cutover(manifest, platform, launchctl=str(fake))
    assert (platform.home / "body/CLAUDE.md").is_file()


def test_claude_key_matches_the_folder_names_claude_code_uses() -> None:
    assert cutover.claude_key(Path("/srv/work/body")) == "-srv-work-body"
    assert cutover.claude_key(Path("/srv/agent-platform/agents/body")) == "-srv-agent-platform-agents-body"
    assert cutover.claude_key(Path("/srv/x_y.z")) == "-srv-x-y-z"


def test_blockers_name_running_sessions_except_the_allowed_ones(made_up: tuple[Path, Platform], monkeypatch) -> None:
    manifest_dir, platform = made_up
    manifest = load(manifest_dir, platform.root / "config/platform")
    build.build(manifest, platform, envs=False)
    monkeypatch.setattr(cutover.processes, "pids_named", lambda name: [111, 222])

    assert cutover.blockers(manifest, platform) == ["claude is running (pid 111 222): end every session first"]
    assert cutover.blockers(manifest, platform, allowed_pids=frozenset({111})) == [
        "claude is running (pid 222): end every session first"]
    assert cutover.blockers(manifest, platform, allowed_pids=frozenset({111, 222})) == []


def test_blockers_name_what_a_step_would_not_find_before_anything_is_stopped(
        switched: tuple[Platform, object, Path]) -> None:
    platform, manifest, fake = switched
    home = platform.home
    (home / "old-state/data/bindings.json").unlink()
    (home / "old-state/data").rmdir()
    (home / ".zshrc").unlink()

    assert cutover.blockers(manifest, platform, process_names=()) == [
        f"copy:~/old-state/data: {home / 'old-state/data'} does not exist",
        f"rewrite:~/.zshrc: {home / '.zshrc'} does not exist"]
    assert not (home.parent / "launchctl.log").exists()


def test_blockers_skip_the_sources_of_steps_already_done(switched: tuple[Platform, object, Path]) -> None:
    platform, manifest, fake = switched
    (platform.root / "state/refuse").write_text("")
    with pytest.raises(cutover.CutoverError, match="run:settings"):
        cutover.cutover(manifest, platform, launchctl=str(fake))
    (platform.home / "body").unlink()
    (platform.home / ".zshrc").unlink()

    assert cutover.blockers(manifest, platform, process_names=()) == []


@pytest.fixture()
def replaced(made_up: tuple[Path, Platform]) -> tuple[Platform, object]:
    """A built platform whose machine service com.example.old stands in for the product's com.example.tool."""
    manifest_dir, platform = made_up
    home = platform.home
    (platform.root / "config/platform/services.toml").write_text(
        '[[service]]\nlabel = "com.example.old"\nreplaces = "com.example.tool"\ntool = "tool"\n'
        'working_directory = "{root}/tools/tool"\nprogram = ["{env}/bin/tool"]\n'
        'logs = "{root}/state/tool/logs/old"\nkeep_alive = true\n')
    agents = home / "Library/LaunchAgents"
    agents.mkdir(parents=True)
    (agents / "com.example.old.plist").write_text("before the platform\n")
    manifest = load(manifest_dir, platform.root / "config/platform")
    build.build(manifest, platform, envs=False)
    return platform, manifest


def test_a_replaced_service_is_stopped_first_and_its_plist_comes_back_on_rollback(replaced: tuple[Platform, object]) -> None:
    platform, manifest = replaced
    home = platform.home
    agents = home / "Library/LaunchAgents"
    log = home.parent / "launchctl.log"
    fake = _fake_launchctl(home)

    cutover.cutover(manifest, platform, launchctl=str(fake))

    calls = log.read_text().splitlines()
    assert calls[0].startswith("bootout") and calls[0].endswith("/com.example.weekly")
    assert any(call.startswith("bootout") and call.endswith("/com.example.old") for call in calls[:2])
    assert not any("com.example.tool" in call for call in calls)
    assert b"com.example.old" in (agents / "com.example.old.plist").read_bytes()

    cutover.rollback(manifest, platform, launchctl=str(fake))

    assert (agents / "com.example.old.plist").read_text() == "before the platform\n"


def test_a_copy_fills_an_empty_folder_the_build_made(switched: tuple[Platform, object, Path]) -> None:
    platform, manifest, fake = switched
    (platform.root / "state/tool/data").mkdir(parents=True)

    cutover.cutover(manifest, platform, launchctl=str(fake))

    assert json.loads((platform.root / "state/tool/data/bindings.json").read_text())["jsonl_path"]


def test_a_stopping_service_is_waited_for_before_its_label_starts_again(replaced: tuple[Platform, object]) -> None:
    platform, manifest = replaced
    fake = _fake_launchctl(platform.home, loaded=("com.example.old",), linger_looks=3)
    loaded = platform.home.parent / "launchd"

    cutover.cutover(manifest, platform, launchctl=str(fake))

    assert (loaded / "com.example.old").read_text() == "running"

    cutover.rollback(manifest, platform, launchctl=str(fake))

    assert (loaded / "com.example.old").read_text() == "running"


def test_a_service_that_never_leaves_launchd_stops_the_cutover(replaced: tuple[Platform, object], monkeypatch) -> None:
    platform, manifest = replaced
    fake = _fake_launchctl(platform.home, loaded=("com.example.old",), linger_looks=1_000_000)
    monkeypatch.setattr(cutover, "STOP_WAIT_S", 0.3)

    with pytest.raises(cutover.CutoverError, match="com.example.old: still loaded"):
        cutover.cutover(manifest, platform, launchctl=str(fake))


def test_a_rollback_that_cannot_start_a_service_again_stops_and_resumes(replaced: tuple[Platform, object]) -> None:
    platform, manifest = replaced
    fake = _fake_launchctl(platform.home, loaded=("com.example.old",))
    loaded = platform.home.parent / "launchd"
    cutover.cutover(manifest, platform, launchctl=str(fake))
    (loaded / "refuse").write_text("")

    with pytest.raises(cutover.CutoverError, match="bootstrap com.example.old: exited 5"):
        cutover.rollback(manifest, platform, launchctl=str(fake))
    assert not (loaded / "com.example.old").exists()

    (loaded / "refuse").unlink()
    cutover.rollback(manifest, platform, launchctl=str(fake))

    assert (loaded / "com.example.old").read_text() == "running"
    assert (platform.home / "Library/LaunchAgents/com.example.old.plist").read_text() == "before the platform\n"


def _install_outside_the_steps(manifest, platform: Platform, label: str) -> tuple[object, Path]:
    """Declare one more service and put its plist in as `update` does; return the new manifest and the plist."""
    added = dataclasses.replace(manifest.services[0], label=label)
    manifest = dataclasses.replace(manifest, services=manifest.services + (added,))
    installed = platform.in_home(f"Library/LaunchAgents/{label}.plist")
    installed.parent.mkdir(parents=True, exist_ok=True)
    installed.write_bytes(build.stage_service(added, manifest, platform, "uv").read_bytes())
    (platform.home.parent / "launchd" / label).write_text("running")
    return manifest, installed


@pytest.mark.parametrize("recorded", [True, False])
def test_rollback_takes_out_a_service_installed_after_the_cutover(
        switched: tuple[Platform, object, Path], recorded: bool) -> None:
    platform, manifest, fake = switched
    cutover.cutover(manifest, platform, launchctl=str(fake))
    manifest, installed = _install_outside_the_steps(manifest, platform, "com.example.added")
    if recorded:
        update_record.save(platform, {"repos": {}, "services": {"com.example.added": {"state": "installed"}}})

    lines = cutover.rollback(manifest, platform, launchctl=str(fake))

    assert lines[-1] == "undone  install:com.example.added"
    assert [line for line in lines if "install:" in line] == lines[-1:]
    assert not installed.exists() and not (platform.home.parent / "launchd/com.example.added").exists()
    assert update_record.load(platform)["services"] == {}


def test_rollback_takes_out_an_installed_service_that_is_no_longer_declared(
        switched: tuple[Platform, object, Path]) -> None:
    platform, manifest, fake = switched
    cutover.cutover(manifest, platform, launchctl=str(fake))
    _, installed = _install_outside_the_steps(manifest, platform, "com.example.added")
    gone = platform.home.parent / "launchd/com.example.gone"
    gone.write_text("running")
    update_record.save(platform, {"repos": {}, "services": {"com.example.added": {"state": "installed"},
                                                            "com.example.gone": {"state": "installed"}}})

    lines = cutover.rollback(manifest, platform, launchctl=str(fake))

    assert lines[-2:] == ["undone  install:com.example.added", "undone  install:com.example.gone"]
    assert not installed.exists() and not gone.exists()
    assert update_record.load(platform)["services"] == {}


def test_a_resumed_rollback_leaves_the_plist_from_before_the_platform(replaced: tuple[Platform, object]) -> None:
    platform, manifest = replaced
    fake = _fake_launchctl(platform.home, loaded=("com.example.old",))
    cutover.cutover(manifest, platform, launchctl=str(fake))
    manifest, installed = _install_outside_the_steps(manifest, platform, "com.example.added")
    (platform.home.parent / "launchd/refuse").write_text("")
    with pytest.raises(cutover.CutoverError, match="bootstrap com.example.old: exited 5"):
        cutover.rollback(manifest, platform, launchctl=str(fake))
    assert installed.is_file()
    (platform.home.parent / "launchd/refuse").unlink()

    # The steps left to undo no longer include the plist that was put back, which is not this platform's to remove.
    lines = cutover.rollback(manifest, platform, launchctl=str(fake))

    assert lines[-1] == "undone  install:com.example.added"
    assert (platform.home / "Library/LaunchAgents/com.example.old.plist").read_text() == "before the platform\n"
    assert not installed.exists()


def test_rollback_takes_no_service_out_while_an_update_runs(
        made_up: tuple[Path, Platform], switched: tuple[Platform, object, Path], monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    manifest_dir, _ = made_up
    platform, manifest, fake = switched
    cutover.cutover(manifest, platform, launchctl=str(fake))
    _, installed = _install_outside_the_steps(manifest, platform, "com.example.added")
    update_record.save(platform, {"repos": {}, "services": {"com.example.added": {"state": "installed"}}})
    monkeypatch.setenv("PLATFORM_LAUNCHCTL", str(fake))
    argv = ["--root", str(platform.root), "--home", str(platform.home), "--manifest", str(manifest_dir), "rollback"]
    with (platform.root / LOCK_FILE).open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert command.main(argv) == 1

    printed = capsys.readouterr().out.splitlines()
    assert printed[-1] == "failed  another update is running; run rollback again in a minute"
    assert "undone  move:~/body" in printed
    assert installed.is_file() and (platform.home.parent / "launchd/com.example.added").exists()
    assert "com.example.added" in update_record.load(platform)["services"]

    assert command.main(argv) == 0
    assert capsys.readouterr().out.splitlines() == ["undone  install:com.example.added"]
    assert not installed.exists() and update_record.load(platform)["services"] == {}
