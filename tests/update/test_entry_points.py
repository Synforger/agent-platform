"""The links and commands `platform update` puts into the home: what is put in, what is left and said once, what is
recorded for `platform rollback`."""
import json
import os
from pathlib import Path

import pytest

from agent_platform.check import check
from agent_platform.core.manifest import CommandEntry, LinkEntry, Manifest, RepoEntry
from agent_platform.core.platform import Platform
from agent_platform.cutover import cutover
from agent_platform.update import entry_points, record, update
from agent_platform.update._internal import entry_point_plan
from agent_platform.update._internal.entry_point_plan import Found

LINK = LinkEntry(at=".local/bin/heavy-run", to="tools/tool/bin/heavy-run")
COMMAND = CommandEntry(name="deck", tool="tool", run=("deck",))
# A launchctl that lists nothing: the rollback takes the one started service out without waiting for it to leave.
FAKE_LAUNCHCTL = "#!/bin/sh\n[ \"$1\" = print ] && exit 113\nexit 0\n"


class Machine:
    """A switched-over platform whose manifest declares one link and one command, with the home empty of both."""

    def __init__(self, tmp_path: Path) -> None:
        self.platform = Platform(root=tmp_path / "root", home=tmp_path / "home")
        self.platform.home.mkdir()
        self.repo = RepoEntry(name="tool", url="x", path="tools/tool", branch="develop", env=True)
        self.said: dict[str, str] = {}
        self.launchctl = tmp_path / "launchctl"
        self.launchctl.write_text(FAKE_LAUNCHCTL)
        self.launchctl.chmod(0o755)
        self.switch_over()

    def switch_over(self, *steps: dict) -> None:
        """Record a switch-over that started a service (and the steps given, as the switch-over records them)."""
        path = self.platform.root / cutover.RECORD_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([{"id": "start:com.example.tool", "kind": "start",
                                     "undo": {"label": "com.example.tool"}}, *steps]))

    def manifest(self, *, links: tuple[LinkEntry, ...] = (LINK,), commands: tuple[CommandEntry, ...] = (COMMAND,),
                 ) -> Manifest:
        """The manifest declaring these links and commands."""
        return Manifest(folders=(), roles=("state",), envs="envs", repos=(self.repo,), links=links, commands=commands)

    def run(self, **declared: tuple) -> tuple[list[str], int]:
        """One placing pass over the declaration."""
        return entry_points.place_entry_points(self.manifest(**declared), self.platform, self.said)

    def link(self) -> Path:
        """Where the declared link belongs."""
        return self.platform.in_home(LINK.at)

    def command(self) -> Path:
        """Where the declared command belongs."""
        return self.platform.in_home(f".local/bin/{COMMAND.name}")

    def steps(self) -> list[str]:
        """The ids of the steps in the switch-over's record."""
        return [step["id"] for step in json.loads((self.platform.root / cutover.RECORD_FILE).read_text())]


@pytest.fixture()
def machine(tmp_path: Path) -> Machine:
    return Machine(tmp_path)


def test_a_new_link_and_command_are_put_in_the_home_and_staged(machine: Machine) -> None:
    lines, failures = machine.run()
    assert failures == 0
    assert lines == [f"place   link {machine.link()} -> {machine.platform.root / LINK.to}", f"place   command {machine.command()}"]
    assert os.readlink(machine.link()) == str(machine.platform.root / LINK.to)
    staged = machine.platform.staged_dir()
    assert machine.command().read_bytes() == (staged / "bin/deck").read_bytes()
    assert os.access(machine.command(), os.X_OK)
    assert json.loads((staged / "links.json").read_text()) == [
        {"at": str(machine.link()), "to": str(machine.platform.root / LINK.to)}]


def test_a_run_that_changes_nothing_says_nothing_and_touches_nothing(machine: Machine) -> None:
    machine.run()
    before = (machine.command().stat().st_mtime_ns, machine.link().lstat().st_mtime_ns, machine.steps())
    assert machine.run() == ([], 0)
    assert (machine.command().stat().st_mtime_ns, machine.link().lstat().st_mtime_ns, machine.steps()) == before


def test_what_is_there_already_is_left_unrecorded_when_it_is_what_the_declaration_wants(machine: Machine) -> None:
    machine.link().parent.mkdir(parents=True)
    machine.link().symlink_to(machine.platform.root / LINK.to)
    assert machine.run(commands=()) == ([], 0)
    assert machine.steps() == ["start:com.example.tool"]


def test_a_link_to_another_place_a_hand_written_file_and_a_folder_are_not_replaced_and_said_once(machine: Machine) -> None:
    machine.link().parent.mkdir(parents=True)
    machine.link().symlink_to("/somewhere/else")
    machine.command().write_text("#!/bin/sh\necho mine\n")
    lines, failures = machine.run()
    assert failures == 0
    assert [line.split(":")[0] for line in lines] == [f"skip    {machine.link()}", f"skip    {machine.command()}"]
    assert "leads to /somewhere/else" in lines[0] and "written by hand" in lines[1]
    assert os.readlink(machine.link()) == "/somewhere/else" and machine.command().read_text() == "#!/bin/sh\necho mine\n"
    assert machine.run() == ([], 0)
    assert machine.steps() == ["start:com.example.tool"]
    machine.link().unlink()
    machine.link().mkdir()
    assert "is something that is not a plain file, or cannot be read" in machine.run()[0][0]


def test_a_script_that_cannot_be_read_is_left_as_it_is_and_does_not_stop_the_run(machine: Machine) -> None:
    machine.link().parent.mkdir(parents=True)
    machine.command().write_text("#!/bin/sh\n")
    machine.command().chmod(0)
    lines, failures = machine.run(links=())
    machine.command().chmod(0o644)
    assert failures == 0 and lines == [f"skip    {machine.command()}: is something that is not a plain file, or cannot be read, the declaration "
                                       f"wants the command's script (left as it is)"]


def test_a_place_left_is_named_by_check_and_put_in_once_it_is_cleared(machine: Machine) -> None:
    machine.link().parent.mkdir(parents=True)
    machine.command().write_text("#!/bin/sh\necho mine\n")
    machine.run()
    assert check._entry_points(machine.manifest(), machine.platform) == [
        f"entry point not installed: {machine.command()} differs from {machine.platform.staged_dir() / 'bin/deck'}"]
    machine.command().unlink()
    assert machine.run()[0] == [f"place   command {machine.command()}"]
    assert check._entry_points(machine.manifest(), machine.platform) == []
    assert machine.said == {}


def test_a_machine_that_has_not_switched_over_is_left_as_it_is(machine: Machine) -> None:
    (machine.platform.root / cutover.RECORD_FILE).write_text("[]")
    assert machine.run() == ([], 0)
    assert not machine.link().exists() and not machine.link().is_symlink() and not machine.platform.staged_dir().exists()


def test_a_link_no_longer_declared_stays_and_is_forgotten(machine: Machine) -> None:
    machine.link().parent.mkdir(parents=True)
    machine.link().symlink_to("/somewhere/else")
    machine.run(commands=())
    assert machine.said
    machine.run(links=(), commands=())
    assert machine.said == {} and machine.link().is_symlink()


def test_a_step_the_switch_over_recorded_is_not_recorded_twice(machine: Machine) -> None:
    machine.switch_over({"id": f"link:{machine.link()}", "kind": "link",
                         "undo": {"file": str(machine.link()), "backup": "kept", "made": []}})
    machine.run(commands=())
    assert machine.steps().count(f"link:{machine.link()}") == 1


def test_a_failure_to_put_in_is_a_failure_and_tried_again_next_run(machine: Machine) -> None:
    machine.link().parent.parent.mkdir(parents=True)
    machine.link().parent.write_text("a file where the folder belongs")
    lines, failures = machine.run(commands=())
    assert failures == 1 and lines[0].startswith(f"failed  link {machine.link()}")
    machine.link().parent.unlink()
    assert machine.run(commands=())[1] == 0 and machine.link().is_symlink()


def test_update_puts_in_what_the_manifest_files_declare_after_the_pull_and_keeps_the_record(machine: Machine) -> None:
    declared = machine.manifest()
    lines, failures = update.update(Manifest(folders=(), roles=("state",), envs="envs", repos=()), machine.platform,
                                    launchctl=str(machine.launchctl), reload_manifest=lambda: declared)
    assert failures == 0 and [line.split()[0] for line in lines[:2]] == ["place", "place"]
    assert machine.link().is_symlink() and machine.command().is_file()
    assert record.load(machine.platform)["entry_points"] == {}
    machine.link().parent.joinpath("other").symlink_to("/x")
    machine.link().unlink()
    machine.link().symlink_to("/else")
    update.update(declared, machine.platform, launchctl=str(machine.launchctl))
    assert list(record.load(machine.platform)["entry_points"]) == [str(machine.link())]


def test_a_rollback_takes_out_what_update_put_in_and_the_folders_it_made(machine: Machine) -> None:
    machine.run()
    lines = cutover.rollback(machine.manifest(), machine.platform, launchctl=str(machine.launchctl))
    assert f"undone  link:{machine.link()}" in lines and "undone  command:deck" in lines
    assert not machine.link().is_symlink() and not machine.command().exists()
    assert not (machine.platform.home / ".local").exists()


def test_a_link_is_judged_by_where_it_leads_and_a_command_by_its_script() -> None:
    nothing, a_file = Found(entry_point_plan.NOTHING), Found(entry_point_plan.FILE, content=b"x")
    assert entry_point_plan.judge_link(nothing, "/a").action == entry_point_plan.PLACE
    assert entry_point_plan.judge_link(Found(entry_point_plan.LINK, target="/a"), "/a").action == entry_point_plan.SAME
    assert entry_point_plan.judge_link(a_file, "/a").reason == "is a file, the declaration wants a link to /a"
    assert entry_point_plan.judge_command(nothing, b"x").action == entry_point_plan.PLACE
    assert entry_point_plan.judge_command(a_file, b"x").action == entry_point_plan.SAME
    assert entry_point_plan.judge_command(Found(entry_point_plan.LINK, target="/b"), b"x").reason == (
        "is a link to /b, the declaration wants the command's script")
