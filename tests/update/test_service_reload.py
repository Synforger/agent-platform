"""The plists of the resident services against a made-up launchd: what is reloaded, what is left, what is written down."""
import dataclasses
import json
import plistlib
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from agent_platform._common import launchd
from agent_platform.build import build
from agent_platform.check import check
from agent_platform.core.manifest import Manifest, RepoEntry, ServiceEntry, load
from agent_platform.core.platform import Platform
from agent_platform.update import record, service_reload, update

LABEL = "com.example.tool"
# A launchd that keeps what it is told in files: `loaded/<label>` holds the plist it loaded, `leaving/<label>` counts
# the `print`s that still show a service after its bootout. Three files name a text in a plist: `refuse-if` one it will
# not load, `crash-if` one it keeps loaded while the process dies and is started again (as with `keep_alive`), and
# `stuck-if` one it will not let go of.
FAKE_LAUNCHCTL = """#!{python}
import sys
from pathlib import Path

state = Path({state!r})


def named(name, plist):
    marker = state / name
    return marker.exists() and marker.read_bytes() in plist.read_bytes()


with (state / "calls.log").open("a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
command, label = sys.argv[1], sys.argv[-1].rsplit("/", 1)[-1]
loaded, leaving = state / "loaded" / label, state / "leaving" / label
if command == "print":
    if leaving.exists():
        left = int(leaving.read_text())
        if left > 0:
            leaving.write_text(str(left - 1))
        else:
            leaving.unlink()
            loaded.unlink()
    if not loaded.exists():
        sys.exit(113)
    pid = len((state / "calls.log").read_text().splitlines()) if named("crash-if", loaded) else 42
    print(f"\\tstate = running\\n\\tpid = {{pid}}")
elif command == "bootout":
    if loaded.exists() and not named("stuck-if", loaded):
        leaving.write_text(str(int((state / "lag").read_text())) if (state / "lag").exists() else "0")
elif command == "bootstrap":
    plist = Path(sys.argv[-1])
    loaded = state / "loaded" / plist.stem
    if loaded.exists() or named("refuse-if", plist):
        sys.exit(5)
    loaded.write_bytes(plist.read_bytes())
sys.exit(0)
"""


class Machine:
    """A platform with one declared service whose plist is installed and loaded, and the fakes that watch it."""

    def __init__(self, tmp_path: Path) -> None:
        self.platform = Platform(root=tmp_path / "root", home=tmp_path / "home")
        self.state = tmp_path / "launchd"
        for folder in ("loaded", "leaving"):
            (self.state / folder).mkdir(parents=True)
        self.launchctl = tmp_path / "launchctl"
        self.launchctl.write_text(FAKE_LAUNCHCTL.format(python=sys.executable, state=str(self.state)))
        self.launchctl.chmod(0o755)
        self.service = ServiceEntry(label=LABEL, tool="tool", working_directory="{root}", program=("/bin/true",),
                                    logs="{root}/state/tool/serve", keep_alive=True)
        self.repo = RepoEntry(name="tool", url="x", path="tools/tool", branch="develop")
        self.record: dict = {}
        self.waits = launchd.Waits(stop_s=2.0, start_s=0.3, settle_s=0.0, look_s=0.01)
        (self.platform.in_home("Library/LaunchAgents")).mkdir(parents=True)
        self.install(self.service)

    def manifest(self, service: ServiceEntry | None = None, repo: RepoEntry | None = None) -> Manifest:
        """A manifest declaring the (changed) service and the tool's repository."""
        return Manifest(folders=(), roles=("state",), envs="envs", repos=(repo or self.repo,),
                        services=(service or self.service,))

    def install(self, service: ServiceEntry, *, loaded: bool = True, binary: bool = False) -> None:
        """Put the plist `service` makes into LaunchAgents, as the cutover does."""
        manifest = self.manifest(service)
        staged = build.stage_service(service, manifest, self.platform, "uv")
        body = plistlib.loads(staged.read_bytes())
        target = self.platform.in_home(f"Library/LaunchAgents/{service.label}.plist")
        target.write_bytes(plistlib.dumps(body, fmt=plistlib.FMT_BINARY if binary else plistlib.FMT_XML))
        if loaded:
            (self.state / "loaded" / service.label).write_bytes(target.read_bytes())

    def switch_over(self, *steps: str) -> None:
        """Record the steps a switch-over has done (by default one that started a service)."""
        path = self.platform.root / "state/platform/cutover.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([{"id": step, "kind": step.split(":")[0], "undo": {}}
                                    for step in steps or ("start:com.example.other",)]))

    def uninstall(self, *, keep_loaded: bool = False) -> None:
        """Take the service's plist out of LaunchAgents, and what launchd holds of it unless told to keep that."""
        self.plist_path().unlink()
        if not keep_loaded:
            (self.state / "loaded" / LABEL).unlink()

    def plist_path(self) -> Path:
        """Where the service's plist is installed."""
        return self.platform.in_home(f"Library/LaunchAgents/{LABEL}.plist")

    def run(self, service: ServiceEntry | None = None, repo: RepoEntry | None = None) -> tuple[list[str], int]:
        """One reload pass over the services as declared now."""
        return service_reload.reload_services(self.manifest(service, repo), self.platform, self.record,
                                              launchctl=str(self.launchctl), uv="uv", waits=self.waits)

    def calls(self) -> list[str]:
        """The launchctl commands received, one word each (`print`, `bootout`, `bootstrap`)."""
        log = self.state / "calls.log"
        return [line.split()[0] for line in log.read_text().splitlines()] if log.exists() else []

    def force(self, service: ServiceEntry | None = None) -> tuple[list[str], int]:
        """`platform reload` of the service as declared now."""
        return service_reload.reload_labels([LABEL], self.manifest(service), self.platform, self.record,
                                            launchctl=str(self.launchctl), uv="uv", waits=self.waits)

    def mark(self, name: str, interval: int) -> None:
        """Make the fake treat the plist with this `interval` as `name` says (`crash-if`, `stuck-if`)."""
        (self.state / name).write_text(f"<integer>{interval}</integer>")

    def loaded(self) -> dict:
        """The plist launchd holds, whatever the file in LaunchAgents says."""
        return plistlib.loads((self.state / "loaded" / LABEL).read_bytes())

    def installed(self) -> dict:
        """The plist in LaunchAgents."""
        return plistlib.loads(self.platform.in_home(f"Library/LaunchAgents/{LABEL}.plist").read_bytes())


@pytest.fixture(autouse=True)
def quick_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """The waits `update` uses for launchd, short enough for a fake that answers at once."""
    monkeypatch.setattr(update, "SETTLE_S", 0)
    monkeypatch.setattr(update, "START_WAIT_S", 0.3)
    monkeypatch.setattr(update, "STOP_WAIT_S", 2.0)
    monkeypatch.setattr(update, "LOOK_INTERVAL_S", 0.01)


@pytest.fixture()
def machine(tmp_path: Path) -> Machine:
    return Machine(tmp_path)


def _changed(machine: Machine, **fields) -> ServiceEntry:
    """The declared service with a field changed (a plist that no longer matches the installed one)."""
    return dataclasses.replace(machine.service, **fields)


def test_a_plist_with_the_same_content_is_left_alone_whatever_its_file_format(machine: Machine) -> None:
    machine.install(machine.service, binary=True)
    assert machine.run() == ([], 0)
    assert set(machine.calls()) <= {"print"}
    assert "state" not in machine.record[LABEL]


def test_a_changed_plist_is_reloaded_after_launchd_has_let_go_of_the_old_one(machine: Machine) -> None:
    (machine.state / "lag").write_text("3")
    declared = _changed(machine, interval=600)
    lines, failures = machine.run(declared)
    assert (lines, failures) == ([f"reload  {LABEL}"], 0)
    assert machine.installed()["StartInterval"] == 600
    calls = machine.calls()
    assert calls.index("bootout") < calls.index("bootstrap")
    assert calls[calls.index("bootout") + 1:calls.index("bootstrap")].count("print") >= 3
    assert machine.record[LABEL]["state"] == service_reload.RELOADED
    assert machine.run(declared) == ([], 0)
    assert machine.calls().count("bootout") == 1


def test_a_changed_program_name_is_not_reloaded_and_the_wait_is_dated_from_the_first_run(machine: Machine) -> None:
    declared = _changed(machine, launcher=False)
    lines, failures = machine.run(declared)
    assert failures == 0 and lines[0].startswith(f"waiting {LABEL}: program name")
    assert "bootout" not in machine.calls() and machine.installed()["ProgramArguments"][0] != "/bin/true"
    first = machine.record[LABEL]
    assert first["state"] == service_reload.WAITING and first["reason"] == "name" and first["to"] == "/bin/true"
    assert machine.run(declared) == ([], 0)
    assert machine.record[LABEL]["since"] == first["since"]


def test_a_service_goes_back_to_normal_once_a_person_has_reloaded_it(machine: Machine) -> None:
    declared = _changed(machine, launcher=False)
    machine.run(declared)
    machine.install(declared)
    assert machine.run(declared) == ([], 0)
    assert "state" not in machine.record[LABEL]


def test_a_busy_service_is_left_until_its_hold_command_stops_saying_so(machine: Machine, tmp_path: Path) -> None:
    busy = tmp_path / "busy"
    busy.touch()
    declared = _changed(machine, interval=600, hold_restart=("test", "-e", str(busy)))
    lines, failures = machine.run(declared)
    assert failures == 0 and lines[0].startswith(f"held    {LABEL}")
    assert machine.record[LABEL]["state"] == service_reload.HELD
    assert machine.run(declared) == ([], 0)
    busy.unlink()
    assert machine.run(declared) == ([f"reload  {LABEL}"], 0)
    assert machine.record[LABEL]["state"] == service_reload.RELOADED


def test_a_service_without_a_hold_command_uses_its_repositorys_and_its_own_wins(machine: Machine, tmp_path: Path) -> None:
    busy = tmp_path / "busy"
    busy.touch()
    repo = dataclasses.replace(machine.repo, hold_restart=("test", "-e", str(busy)))
    declared = _changed(machine, interval=600)
    assert machine.run(declared, repo)[0][0].startswith(f"held    {LABEL}")
    own = _changed(machine, interval=600, hold_restart=("false",))
    assert machine.run(own, repo)[0] == [f"reload  {LABEL}"]


def test_a_failed_load_puts_the_old_plist_back_and_stops_trying_after_three_attempts(machine: Machine) -> None:
    (machine.state / "refuse-if").write_text("777")
    old = machine.installed()
    declared = _changed(machine, interval=777)
    for attempt in range(1, service_reload.RELOAD_ATTEMPTS_ALLOWED + 1):
        lines, failures = machine.run(declared)
        assert failures == 1 and lines[0].startswith(f"failed  {LABEL}: bootstrap: exited 5")
        assert "the old plist is back" in lines[0]
        assert machine.record[LABEL]["action"] == service_reload.RELOAD_ACTION
        assert machine.record[LABEL]["attempts"] == attempt
        assert machine.installed() == old and (machine.state / "loaded" / LABEL).exists()
    bootouts = machine.calls().count("bootout")
    assert machine.run(declared) == ([], 0)
    assert machine.calls().count("bootout") == bootouts
    assert machine.run(_changed(machine, interval=778))[0] == [f"reload  {LABEL}"]


def test_a_new_plist_that_dies_after_loading_leaves_launchd_with_the_old_one(machine: Machine) -> None:
    machine.mark("crash-if", 777)
    old = machine.installed()
    lines, failures = machine.run(_changed(machine, interval=777))
    assert failures == 1 and lines[0].startswith(f"failed  {LABEL}: start: process")
    assert "the old plist is back" in lines[0]
    assert machine.installed() == old
    assert machine.loaded() == old


def test_an_old_plist_that_does_not_run_either_is_said_so(machine: Machine) -> None:
    machine.install(_changed(machine, interval=700))
    (machine.state / "crash-if").write_text("<key>Label</key>")
    lines, failures = machine.run(_changed(machine, interval=777))
    assert failures == 1 and "the old plist is back, but the service does not run with it" in lines[0]
    assert machine.loaded()["StartInterval"] == 700


def test_a_new_plist_launchd_will_not_let_go_of_is_said_and_reloaded_once_it_can_be(machine: Machine) -> None:
    machine.waits = launchd.Waits(stop_s=0.3, start_s=0.3, settle_s=0.0, look_s=0.01)
    machine.mark("crash-if", 777)
    machine.mark("stuck-if", 777)
    old = machine.installed()
    declared = _changed(machine, interval=777)
    lines, _ = machine.run(declared)
    assert "the old plist could not be put back" in lines[0]
    assert machine.installed() == old and machine.loaded()["StartInterval"] == 777
    lines, _ = machine.run(declared)
    assert "bootout: still loaded" in lines[0] and "the old plist could not be put back" in lines[0]
    (machine.state / "stuck-if").unlink()
    assert machine.run() == ([f"reload  {LABEL}"], 0)
    assert machine.loaded() == old
    assert machine.record[LABEL]["state"] == service_reload.RELOADED


def test_a_load_that_is_owed_outlives_a_busy_tool(machine: Machine, tmp_path: Path) -> None:
    busy = tmp_path / "busy"
    machine.waits = launchd.Waits(stop_s=0.3, start_s=0.3, settle_s=0.0, look_s=0.01)
    machine.mark("crash-if", 777)
    machine.mark("stuck-if", 777)
    old = machine.installed()
    hold = ("test", "-e", str(busy))
    machine.run(_changed(machine, interval=777, hold_restart=hold))
    (machine.state / "stuck-if").unlink()
    busy.touch()
    same_as_file = _changed(machine, hold_restart=hold)
    assert machine.run(same_as_file)[0][0].startswith(f"held    {LABEL}")
    busy.unlink()
    assert machine.run(same_as_file) == ([f"reload  {LABEL}"], 0)
    assert machine.loaded() == old


def test_a_service_taken_out_by_a_failed_reload_is_still_loaded_after_a_busy_run(machine: Machine, tmp_path: Path) -> None:
    busy = tmp_path / "busy"
    busy.touch()
    (machine.state / "loaded" / LABEL).unlink()
    machine.record[LABEL] = {"state": service_reload.FAILED, "since": "2026-11-01T00:00:00+09:00"}
    declared = _changed(machine, hold_restart=("test", "-e", str(busy)))
    assert machine.run(declared)[0][0].startswith(f"held    {LABEL}")
    busy.unlink()
    assert machine.run(declared) == ([f"reload  {LABEL}"], 0)
    assert machine.loaded() == machine.installed()


def test_a_forced_reload_after_a_failure_loads_again_though_the_file_matches_the_declaration(machine: Machine) -> None:
    machine.mark("crash-if", 777)
    machine.run(_changed(machine, interval=777))
    bootouts = machine.calls().count("bootout")
    assert machine.force() == ([f"reload  {LABEL}"], 0)
    assert machine.calls().count("bootout") == bootouts + 1
    assert machine.force() == ([f"same    {LABEL}: the installed plist is what the declaration makes"], 0)


def test_a_service_that_never_leaves_launchd_keeps_its_old_plist_and_is_not_loaded_twice(machine: Machine) -> None:
    (machine.state / "lag").write_text("1000000")
    machine.waits = launchd.Waits(stop_s=0.3, start_s=0.3, settle_s=0.0, look_s=0.01)
    lines, failures = machine.run(_changed(machine, interval=600))
    assert failures == 1 and "bootout: still loaded" in lines[0]
    assert machine.installed().get("StartInterval") is None
    assert "bootstrap" not in machine.calls()


def test_a_service_that_is_not_loaded_gets_its_plist_but_is_not_started(machine: Machine) -> None:
    (machine.state / "loaded" / LABEL).unlink()
    lines, failures = machine.run(_changed(machine, interval=600))
    assert (lines, failures) == ([f"reload  {LABEL} (not loaded, left as it was)"], 0)
    assert machine.installed()["StartInterval"] == 600
    assert set(machine.calls()) <= {"print"}


def test_the_job_that_runs_update_is_never_reloaded_by_itself(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XPC_SERVICE_NAME", LABEL)
    lines, failures = machine.run(_changed(machine, interval=600))
    assert failures == 0 and "it is the job that runs update itself" in lines[0]
    assert machine.record[LABEL]["reason"] == "self" and "bootout" not in machine.calls()


def test_a_forced_reload_goes_through_a_new_name_and_a_busy_tool(machine: Machine, tmp_path: Path) -> None:
    busy = tmp_path / "busy"
    busy.touch()
    declared = _changed(machine, launcher=False, hold_restart=("test", "-e", str(busy)))
    machine.run(declared)
    lines, failures = service_reload.reload_labels([LABEL, "com.example.unknown"], machine.manifest(declared),
                                                   machine.platform, machine.record, launchctl=str(machine.launchctl),
                                                   uv="uv", waits=machine.waits)
    assert lines == [f"reload  {LABEL}", "failed  com.example.unknown: not a declared service"] and failures == 1
    assert machine.installed()["ProgramArguments"][0] == "/bin/true"


def test_what_the_declaration_no_longer_names_is_forgotten_and_a_service_without_a_plist_is_skipped(machine: Machine) -> None:
    machine.record["com.example.gone"] = {"state": service_reload.WAITING, "since": "2026-11-01T00:00:00+09:00"}
    machine.platform.in_home(f"Library/LaunchAgents/{LABEL}.plist").unlink()
    assert machine.run(_changed(machine, interval=600)) == ([], 0)
    assert machine.record == {}


def test_a_service_a_machine_declares_in_place_of_the_products_is_reloaded_and_the_products_is_not(tmp_path: Path) -> None:
    manifest_dir, personal = tmp_path / "manifest", tmp_path / "personal"
    manifest_dir.mkdir()
    personal.mkdir()
    (manifest_dir / "layout.toml").write_text('folders = []\nroles = ["state"]\nenvs = "envs"\n')
    service = ('[[service]]\nlabel = "{label}"\ntool = "tool"\nworking_directory = "{{root}}"\n'
               'program = ["/bin/true"]\nlogs = "{{root}}/state/x"\nkeep_alive = true\n{extra}\n')
    (manifest_dir / "services.toml").write_text(service.format(label="com.product.tool", extra=""))
    (personal / "services.toml").write_text(
        service.format(label="com.machine.tool", extra='replaces = "com.product.tool"\ninterval = 600'))
    machine = Machine(tmp_path / "m")
    manifest = load(manifest_dir, personal)
    assert [entry.label for entry in manifest.services] == ["com.machine.tool"]
    plain = dataclasses.replace(manifest.services[0], interval=None)
    machine.install(plain)
    lines, _ = service_reload.reload_services(manifest, machine.platform, {}, launchctl=str(machine.launchctl),
                                              uv="uv", waits=machine.waits)
    assert lines == ["reload  com.machine.tool"]


def test_update_ends_each_run_by_reloading_from_the_manifest_files_as_they_are_then(machine: Machine) -> None:
    declared = _changed(machine, interval=600)
    manifest = machine.manifest()
    lines, failures = update.update(manifest, machine.platform, launchctl=str(machine.launchctl),
                                    reload_manifest=lambda: machine.manifest(declared))
    assert (lines, failures) == ([f"reload  {LABEL}"], 0)
    assert record.load(machine.platform)["services"][LABEL]["state"] == service_reload.RELOADED


def test_update_says_when_the_manifest_files_cannot_be_read_and_still_keeps_its_record(machine: Machine) -> None:
    def broken() -> Manifest:
        raise ValueError("bad toml")

    lines, failures = update.update(machine.manifest(), machine.platform, launchctl=str(machine.launchctl),
                                    reload_manifest=broken)
    assert failures == 1 and lines == ["failed  services: the manifest files cannot be read: bad toml"]
    assert (machine.platform.root / record.RECORD_FILE).is_file()


def test_a_record_of_the_older_shape_is_read_as_the_repositories(tmp_path: Path) -> None:
    platform = Platform(root=tmp_path, home=tmp_path)
    (tmp_path / "state/platform").mkdir(parents=True)
    (tmp_path / record.RECORD_FILE).write_text('{"tool": {"owed": ["restart"]}}')
    assert record.load(platform) == {"repos": {"tool": {"owed": ["restart"]}}, "services": {}, "entry_points": {}}


def test_the_days_a_service_has_waited_come_from_the_first_run_that_saw_it(machine: Machine) -> None:
    declared = _changed(machine, launcher=False)
    machine.run(declared)
    started = datetime.now().astimezone() - timedelta(days=3)
    machine.record[LABEL]["since"] = started.isoformat(timespec="seconds")
    machine.run(declared)
    assert machine.record[LABEL]["since"] == started.isoformat(timespec="seconds")


def _edit_by_hand(machine: Machine) -> None:
    """Write a key into the installed plist, as someone editing the file would."""
    body = machine.installed()
    body["EnvironmentVariables"] = {**body.get("EnvironmentVariables", {}), "MARK": "1"}
    machine.platform.in_home(f"Library/LaunchAgents/{LABEL}.plist").write_bytes(plistlib.dumps(body))


def _check_sees(machine: Machine, service: ServiceEntry | None = None) -> list[str]:
    """What `platform check` says about hand edits, from the record as the last run left it."""
    record.save(machine.platform, {"repos": {}, "services": machine.record})
    return check._hand_edits(machine.manifest(service), machine.platform)


def test_check_names_a_hand_edit_before_the_next_run_drops_it(machine: Machine) -> None:
    machine.run()
    assert _check_sees(machine) == []
    _edit_by_hand(machine)
    [problem] = _check_sees(machine)
    assert problem.startswith(f"service plist changed by hand: {LABEL} (a reload drops that change")


def test_a_held_reload_says_it_would_drop_a_hand_edit_once(machine: Machine, tmp_path: Path) -> None:
    busy = tmp_path / "busy"
    busy.touch()
    declared = _changed(machine, hold_restart=("test", "-e", str(busy)))
    machine.run(declared)
    _edit_by_hand(machine)
    [line], _ = machine.run(declared)
    assert line.startswith(f"held    {LABEL}") and "drops a change made by hand" in line
    assert machine.run(declared) == ([], 0)
    assert _check_sees(machine, declared)


def test_a_hand_edit_made_while_already_held_is_still_said(machine: Machine, tmp_path: Path) -> None:
    busy = tmp_path / "busy"
    busy.touch()
    machine.run()
    declared = _changed(machine, interval=600, hold_restart=("test", "-e", str(busy)))
    [line], _ = machine.run(declared)
    assert "by hand" not in line and _check_sees(machine, declared) == []
    _edit_by_hand(machine)
    [line], _ = machine.run(declared)
    assert "drops a change made by hand" in line


def test_a_waiting_reload_says_it_would_drop_a_hand_edit(machine: Machine) -> None:
    machine.run()
    _edit_by_hand(machine)
    [line], _ = machine.run(_changed(machine, launcher=False))
    assert line.startswith(f"waiting {LABEL}") and "drops a change made by hand" in line


def test_a_reload_that_dropped_a_hand_edit_says_so_and_reloads_as_before(machine: Machine) -> None:
    machine.run()
    _edit_by_hand(machine)
    [line], failures = machine.run()
    assert failures == 0 and line.startswith(f"reload  {LABEL}") and "dropped a change made by hand" in line
    assert "MARK" not in machine.installed().get("EnvironmentVariables", {})
    assert _check_sees(machine) == []


def test_a_hand_edit_put_back_by_a_failed_reload_is_still_named(machine: Machine) -> None:
    machine.run()
    _edit_by_hand(machine)
    (machine.state / "refuse-if").write_text("<integer>777</integer>")
    declared = _changed(machine, interval=777)
    assert machine.run(declared)[1] == 1
    assert _check_sees(machine, declared)


def test_a_declaration_that_took_in_the_hand_edit_or_a_fresh_install_is_not_named(machine: Machine) -> None:
    machine.run()
    declared = _changed(machine, interval=600)
    machine.install(declared)
    assert _check_sees(machine, declared) == []
    assert machine.run(declared) == ([], 0)
    assert _check_sees(machine, declared) == []


def test_a_service_stopped_on_purpose_is_never_loaded_by_a_reload(machine: Machine) -> None:
    (machine.state / "loaded" / LABEL).unlink()
    machine.record[LABEL] = {"state": service_reload.FAILED, "since": "2026-11-01T00:00:00+09:00"}
    stopped = _changed(machine, interval=600, stopped="waiting for the fix")
    assert machine.run(stopped) == ([f"reload  {LABEL} (not loaded, left as it was)"], 0)
    assert machine.force(stopped)[1] == 0
    assert "bootstrap" not in machine.calls()


def test_update_restarts_the_other_services_of_a_tool_and_not_the_one_stopped_on_purpose(machine: Machine) -> None:
    stopped = _changed(machine, label="com.example.relay", stopped="waiting for the fix")
    assert update.restartable(machine.repo, (machine.service, stopped)) == [machine.service]


@pytest.mark.parametrize("fields", [{}, {"keep_alive": False, "interval": 600}])
def test_update_installs_and_starts_a_service_that_has_no_plist(machine: Machine, fields: dict) -> None:
    machine.switch_over()
    machine.uninstall()
    machine.plist_path().parent.rmdir()
    # A busy tool does not hold back a first start: there is no run to cut short.
    declared = _changed(machine, hold_restart=("true",), **fields)
    lines, failures = update.update(machine.manifest(declared), machine.platform, launchctl=str(machine.launchctl))
    assert (lines, failures) == ([f"install {LABEL}"], 0)
    assert machine.loaded() == machine.installed()
    assert machine.installed().get("StartInterval") == fields.get("interval")
    assert "bootout" not in machine.calls()
    assert record.load(machine.platform)["services"][LABEL]["state"] == service_reload.INSTALLED
    assert update.update(machine.manifest(declared), machine.platform, launchctl=str(machine.launchctl)) == ([], 0)
    assert record.load(machine.platform)["services"][LABEL]["state"] == service_reload.INSTALLED
    assert machine.calls().count("bootstrap") == 1


@pytest.mark.parametrize("fields", [{"stopped": "waiting for the fix"}, {"launcher": False}])
def test_update_does_not_install_a_service_stopped_on_purpose_or_without_the_launcher(machine: Machine,
                                                                                      fields: dict) -> None:
    machine.switch_over()
    machine.uninstall()
    assert machine.run(_changed(machine, **fields)) == ([], 0)
    assert not machine.plist_path().exists() and "bootstrap" not in machine.calls()
    assert machine.record == {}


def test_update_installs_nothing_before_a_switch_over_has_started_a_service(machine: Machine) -> None:
    machine.switch_over(f"stop:{LABEL}", f"plist:{LABEL}")
    machine.uninstall()
    assert machine.run() == ([], 0)
    assert not machine.plist_path().exists() and "bootstrap" not in machine.calls()


def test_a_refused_install_leaves_no_plist_and_stops_trying_after_three_attempts(machine: Machine) -> None:
    machine.switch_over()
    machine.uninstall()
    (machine.state / "refuse-if").write_text("<integer>777</integer>")
    declared = _changed(machine, interval=777)
    for attempt in range(1, service_reload.RELOAD_ATTEMPTS_ALLOWED + 1):
        lines, failures = machine.run(declared)
        assert failures == 1 and lines[0].startswith(f"failed  {LABEL}: bootstrap: exited 5")
        assert "nothing is left installed" in lines[0]
        assert machine.record[LABEL]["state"] == service_reload.FAILED
        assert machine.record[LABEL]["action"] == service_reload.INSTALL_ACTION
        assert machine.record[LABEL]["attempts"] == attempt
        assert not machine.plist_path().exists()
    assert machine.run(declared) == ([], 0)
    assert machine.calls().count("bootstrap") == service_reload.RELOAD_ATTEMPTS_ALLOWED
    assert machine.record[LABEL]["state"] == service_reload.FAILED
    assert machine.run(_changed(machine, interval=778)) == ([f"install {LABEL}"], 0)


def test_an_installed_service_that_does_not_stay_up_is_taken_out_again(machine: Machine) -> None:
    machine.switch_over()
    machine.uninstall()
    machine.mark("crash-if", 777)
    lines, failures = machine.run(_changed(machine, interval=777))
    assert failures == 1 and lines[0].startswith(f"failed  {LABEL}: start: process")
    assert not machine.plist_path().exists() and not (machine.state / "loaded" / LABEL).exists()
    assert machine.record[LABEL]["state"] == service_reload.FAILED


def test_an_install_launchd_will_not_let_go_of_is_said_and_leaves_no_plist(machine: Machine) -> None:
    machine.switch_over()
    machine.uninstall()
    machine.waits = launchd.Waits(stop_s=0.3, start_s=0.3, settle_s=0.0, look_s=0.01)
    machine.mark("crash-if", 777)
    machine.mark("stuck-if", 777)
    lines, failures = machine.run(_changed(machine, interval=777))
    assert failures == 1 and "could not be taken out of launchd" in lines[0]
    assert not machine.plist_path().exists()


def test_a_label_launchd_holds_without_a_plist_is_taken_out_by_a_reload_only(machine: Machine) -> None:
    machine.switch_over()
    machine.uninstall(keep_loaded=True)
    declared = _changed(machine, interval=600)
    lines, failures = machine.run(declared)
    assert failures == 1 and lines[0].startswith(f"failed  {LABEL}: bootstrap: exited 5")
    assert "bootout" not in machine.calls() and (machine.state / "loaded" / LABEL).exists()
    assert not machine.plist_path().exists()
    assert machine.force(declared) == ([f"install {LABEL}"], 0)
    assert machine.loaded() == machine.installed()


@pytest.mark.parametrize("launcher", [True, False])
def test_a_forced_reload_installs_a_service_that_has_no_plist(machine: Machine, launcher: bool) -> None:
    machine.uninstall()
    declared = _changed(machine, launcher=launcher)
    assert machine.force(declared) == ([f"install {LABEL}"], 0)
    assert machine.loaded() == machine.installed()
    assert (machine.installed()["ProgramArguments"][0] == "/bin/true") is not launcher
    assert machine.record[LABEL]["state"] == service_reload.INSTALLED


def test_a_failed_reload_of_a_service_update_does_not_install_stays_recorded(machine: Machine) -> None:
    machine.switch_over()
    machine.uninstall()
    (machine.state / "refuse-if").write_text("<integer>777</integer>")
    declared = _changed(machine, launcher=False, interval=777)
    assert machine.force(declared)[1] == 1
    failed = dict(machine.record[LABEL])
    assert machine.run(declared) == ([], 0)
    assert machine.record[LABEL] == failed and machine.calls().count("bootstrap") == 1


def test_a_forced_reload_does_not_install_a_service_stopped_on_purpose(machine: Machine) -> None:
    machine.uninstall()
    lines, failures = machine.force(_changed(machine, stopped="waiting for the fix"))
    assert lines == [f"failed  {LABEL}: not installed, since it is declared stopped (waiting for the fix)"]
    assert failures == 1 and not machine.plist_path().exists() and "bootstrap" not in machine.calls()
