"""Share and take back two made-up accounts' records, stopping at every change to see that a second run finishes it."""
import fcntl
import os
import shutil
import signal
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from agent_platform import __main__ as command
from agent_platform._common import launchd
from agent_platform.core import processes
from agent_platform.core.manifest import Manifest, load
from agent_platform.core.platform import Platform
from agent_platform.records import sharing
from agent_platform.records._internal import client_service, sharing_record
from agent_platform.update.update import LOCK_FILE

SERVICES = """
[[service]]
label = "com.example.client"
tool = "claude-pwa-client"
working_directory = "{home}"
program = ["/bin/sleep", "1"]
logs = "{root}/state/client/serve"
keep_alive = true

[[service]]
label = "com.example.other"
tool = "other"
working_directory = "{home}"
program = ["/bin/sleep", "1"]
logs = "{root}/state/other/serve"
keep_alive = true
"""


@dataclass
class Machine:
    """A made-up machine with two accounts and a launchd that keeps what is loaded."""

    platform: Platform
    manifest: Manifest
    holder: Path
    linked: Path
    loaded: set[str]
    calls: list[str] = field(default_factory=list)

    def share(self, pids: tuple[int, ...] = ()) -> list[str]:
        return sharing.share(self.manifest, self.platform, find_claude=lambda: list(pids))

    def unshare(self, pids: tuple[int, ...] = ()) -> list[str]:
        return sharing.unshare(self.manifest, self.platform, find_claude=lambda: list(pids))


def _write(folder: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        (folder / relative).parent.mkdir(parents=True, exist_ok=True)
        (folder / relative).write_text(text)


def _tree(folder: Path) -> dict[str, str]:
    found = {}
    for current, dirs, files in os.walk(folder):
        for name in dirs + files:
            path = Path(current) / name
            key = str(path.relative_to(folder))
            found[key] = f"-> {os.readlink(path)}" if path.is_symlink() else (
                "<dir>" if path.is_dir() else path.read_text())
    return found


def _machine(base: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    manifest_dir, home, root = base / "manifest", base / "home", base / "root"
    _write(manifest_dir, {
        "layout.toml": 'version = 1\nfolders = ["state"]\nroles = ["state"]\nenvs = "envs"\n',
        "repos.toml": "",
        "services.toml": SERVICES,
    })
    _write(root, {"config/platform/cutover.toml": 'claude_config_dirs = ["~/.claude", "~/.claude-work"]\n'})
    holder, linked = home / ".claude/projects", home / ".claude-work/projects"
    _write(holder, {
        "-body/p1.jsonl": "personal\n",
        "-body/memory/MEMORY.md": "index\n",
        "-personal-only/p2.jsonl": "two\n",
    })
    _write(linked, {
        "-body/w1.jsonl": "work\n",
        "-body/w1/subagents/agent-a.jsonl": "child\n",
        "-body/memory/MEMORY.md": "index\n",
        "-work-only/w2.jsonl": "two\n",
    })
    (holder / "-body/empty-both").mkdir()
    (linked / "-body/empty-both").mkdir()
    (linked / "-empty").mkdir()
    (holder / "-body/same-link").symlink_to("p1.jsonl")
    (linked / "-body/same-link").symlink_to("p1.jsonl")
    _write(home / "Library/LaunchAgents", {"com.example.client.plist": "", "com.example.other.plist": ""})
    machine = Machine(Platform(root=root, home=home), load(manifest_dir, root / "config/platform"),
                      holder, linked, {"com.example.client", "com.example.other"})

    def bootout(launchctl: str, label: str, **waits: float) -> None:
        machine.calls.append(f"stop {label}")
        machine.loaded.discard(label)

    def bootstrap(launchctl: str, plist: Path) -> None:
        machine.calls.append(f"start {plist.stem}")
        machine.loaded.add(plist.stem)

    monkeypatch.setattr(launchd, "bootout", bootout)
    monkeypatch.setattr(launchd, "bootstrap", bootstrap)
    monkeypatch.setattr(launchd, "is_loaded", lambda launchctl, label: label in machine.loaded)
    monkeypatch.setattr(launchd, "wait_until_running", lambda launchctl, label, waits: None)
    return machine


@pytest.fixture()
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    return _machine(tmp_path, monkeypatch)


class Crash(BaseException):
    """The process died here."""


def _crash_at(monkeypatch: pytest.MonkeyPatch, change: int) -> None:
    """Die right before the change numbered `change`, counting every call that changes a file or a folder."""
    made = [0]

    def dying(real):
        def call(*args, **kwargs):
            made[0] += 1
            if made[0] == change:
                raise Crash()
            return real(*args, **kwargs)
        return call

    for name in ("rename", "unlink", "rmdir", "symlink_to", "mkdir", "chmod", "replace"):
        monkeypatch.setattr(Path, name, dying(getattr(Path, name)))
    monkeypatch.setattr(shutil, "copy2", dying(shutil.copy2))


def test_share_leaves_one_folder_with_every_record_and_a_link(machine: Machine) -> None:
    holder_before, linked_before = _tree(machine.holder), _tree(machine.linked)

    lines = machine.share()

    assert machine.linked.is_symlink() and machine.linked.samefile(machine.holder)
    assert _tree(machine.holder) == {**linked_before, **holder_before}
    assert machine.calls == ["stop com.example.client", "start com.example.client"]
    assert any("shared" in line for line in lines)
    assert sharing.problems(machine.platform) == []


def test_share_backs_both_folders_up_in_the_shape_the_guard_keeps_as_records(machine: Machine) -> None:
    holder_before, linked_before = _tree(machine.holder), _tree(machine.linked)

    machine.share()

    copies = sorted(machine.platform.home.glob(".claude-backup-*"))
    assert len(copies) == 2
    assert copies[1].name == f"{copies[0].name}-claude-work"
    assert (_tree(copies[0] / "projects"), _tree(copies[1] / "projects")) == (holder_before, linked_before)
    assert all(not (copy / "sessions").exists() and copy.stat().st_mode & 0o777 == 0o700 for copy in copies)


def test_unshare_puts_back_exactly_what_was_there(machine: Machine) -> None:
    before = _tree(machine.holder), _tree(machine.linked)
    machine.share()

    machine.unshare()

    assert not machine.linked.is_symlink()
    assert (_tree(machine.holder), _tree(machine.linked)) == before
    assert sharing.problems(machine.platform) == []


def test_unshare_gives_back_what_was_written_into_the_work_accounts_records(machine: Machine) -> None:
    machine.share()
    with (machine.holder / "-body/w1.jsonl").open("a") as record:
        record.write("appended\n")
    _write(machine.holder, {"-body/w1/subagents/agent-b.jsonl": "later\n", "-body/new.jsonl": "new\n"})

    machine.unshare()

    assert (machine.linked / "-body/w1.jsonl").read_text() == "work\nappended\n"
    assert (machine.linked / "-body/w1/subagents/agent-b.jsonl").read_text() == "later\n"
    assert (machine.holder / "-body/new.jsonl").read_text() == "new\n"


def test_share_again_after_unshare(machine: Machine) -> None:
    machine.share()
    shared = _tree(machine.holder)
    machine.unshare()

    machine.share()

    assert machine.linked.is_symlink() and _tree(machine.holder) == shared
    assert len(list(machine.platform.home.glob(".claude-backup-*"))) == 5


@pytest.mark.parametrize("then", ["share", "unshare"])
def test_a_share_that_died_at_any_change_is_finished_or_taken_back(tmp_path: Path, then: str) -> None:
    change = 0
    while True:
        change += 1
        with pytest.MonkeyPatch.context() as patch:
            machine = _machine(tmp_path / str(change), patch)
            holder_before, linked_before = _tree(machine.holder), _tree(machine.linked)
            try:
                with pytest.MonkeyPatch.context() as dying:
                    _crash_at(dying, change)
                    machine.share()
            except Crash:
                assert "com.example.client" in machine.loaded
            else:
                break
            if then == "share":
                machine.share()
                assert _tree(machine.holder) == {**linked_before, **holder_before}, change
                assert machine.linked.is_symlink(), change
            else:
                try:
                    machine.unshare()
                except sharing.SharingError as error:
                    assert "not shared" in str(error), change
                assert (_tree(machine.holder), _tree(machine.linked)) == (holder_before, linked_before), change
            assert sharing.problems(machine.platform) == [], change
    assert change > 10


@pytest.mark.parametrize("then", ["share", "unshare"])
def test_an_unshare_that_died_at_any_change_is_finished_or_shared_again(tmp_path: Path, then: str) -> None:
    change = 0
    while True:
        change += 1
        with pytest.MonkeyPatch.context() as patch:
            machine = _machine(tmp_path / str(change), patch)
            separate = _tree(machine.holder), _tree(machine.linked)
            machine.share()
            shared = _tree(machine.holder)
            try:
                with pytest.MonkeyPatch.context() as dying:
                    _crash_at(dying, change)
                    machine.unshare()
            except Crash:
                assert "com.example.client" in machine.loaded
            else:
                break
            if then == "share":
                machine.share()
                assert machine.linked.is_symlink() and _tree(machine.holder) == shared, change
            else:
                try:
                    machine.unshare()
                except sharing.SharingError as error:
                    assert "not shared" in str(error), change
                assert (_tree(machine.holder), _tree(machine.linked)) == separate, change
            assert sharing.problems(machine.platform) == [], change
    assert change > 8


@pytest.mark.parametrize("linked_files, reason", [
    ({"-body/p1.jsonl": "another\n"}, "differs between the two accounts: -body/p1.jsonl"),
    ({"-body/p1.jsonl/inside": "a folder\n"}, "differs between the two accounts: -body/p1.jsonl"),
    ({"-personal-only/p2.jsonl": "two, longer\n"}, "differs between the two accounts: -personal-only/p2.jsonl"),
])
def test_share_refuses_a_name_with_other_content_before_anything_stops(
        machine: Machine, linked_files: dict[str, str], reason: str) -> None:
    _write(machine.linked, linked_files)
    before = _tree(machine.platform.home)

    with pytest.raises(sharing.SharingError, match=reason):
        machine.share()

    assert _tree(machine.platform.home) == before and machine.calls == []


@pytest.mark.parametrize("direction", ["share", "unshare"])
def test_both_directions_refuse_while_claude_runs(machine: Machine, direction: str) -> None:
    if direction == "unshare":
        machine.share()
        machine.calls.clear()
    before = _tree(machine.platform.home)

    with pytest.raises(sharing.SharingError, match=r"claude is running \(pid 41 42\)"):
        getattr(machine, direction)((41, 42))

    assert _tree(machine.platform.home) == before and machine.calls == []


def test_a_claude_that_started_while_the_client_stopped_changes_nothing(machine: Machine) -> None:
    before = _tree(machine.holder), _tree(machine.linked)
    looks = iter([[], [7]])

    with pytest.raises(sharing.SharingError, match="pid 7"):
        sharing.share(machine.manifest, machine.platform, find_claude=lambda: next(looks))

    assert (_tree(machine.holder), _tree(machine.linked)) == before
    assert machine.calls == ["stop com.example.client", "start com.example.client"]


def test_share_refuses_another_disk(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    real = Path.lstat

    def elsewhere(path: Path) -> os.stat_result:
        found = real(path)
        if path != machine.linked:
            return found
        values = list(found)
        values[2] += 1
        return os.stat_result(values)

    monkeypatch.setattr(Path, "lstat", elsewhere)
    with pytest.raises(sharing.SharingError, match="on another disk"):
        machine.share()
    assert machine.calls == []


@pytest.mark.parametrize("second", ["~/.claude", "~/other/../.claude", "~/alias"])
def test_share_refuses_one_folder_named_twice(machine: Machine, second: str) -> None:
    (machine.platform.home / "other").mkdir()
    (machine.platform.home / "alias").symlink_to(machine.holder.parent)
    _write(machine.platform.root, {"config/platform/cutover.toml": f'claude_config_dirs = ["~/.claude", "{second}"]\n'})
    before = _tree(machine.holder)

    with pytest.raises(sharing.SharingError, match="one folder, not two"):
        machine.share()

    assert _tree(machine.holder) == before and machine.calls == []


def test_share_refuses_one_folder_inside_the_other(machine: Machine) -> None:
    (machine.holder / "nested/projects").mkdir(parents=True)
    _write(machine.platform.root, {
        "config/platform/cutover.toml": 'claude_config_dirs = ["~/.claude", "~/.claude/projects/nested"]\n'})

    with pytest.raises(sharing.SharingError, match="one folder, not two"):
        machine.share()

    assert machine.calls == []


@pytest.mark.parametrize("direction", ["share", "unshare"])
def test_a_run_again_starts_the_client_a_killed_run_left_stopped(machine: Machine, direction: str) -> None:
    machine.share()
    if direction == "unshare":
        machine.unshare()
    machine.loaded.discard("com.example.client")

    lines = getattr(machine, direction)()

    assert "already" in lines[0] and "com.example.client" in machine.loaded


@pytest.mark.parametrize("stop", client_service.STOP_SIGNALS)
def test_a_signal_while_the_client_is_stopped_does_not_cut_the_change_short(
        machine: Machine, monkeypatch: pytest.MonkeyPatch, stop: signal.Signals) -> None:
    def cut_short(number: int, frame: object) -> None:
        raise AssertionError("the change was cut short")

    real = sharing._backup

    def signalled(*args: object) -> list[Path]:
        os.kill(os.getpid(), stop)
        return real(*args)

    monkeypatch.setattr(sharing, "_backup", signalled)
    earlier = signal.signal(stop, cut_short)
    try:
        machine.share()
        assert signal.getsignal(stop) is cut_short
    finally:
        signal.signal(stop, earlier)

    assert machine.linked.is_symlink() and "com.example.client" in machine.loaded


def test_the_command_says_a_client_that_does_not_stop_in_one_line(
        machine: Machine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def stuck(launchctl: str, label: str, **waits: float) -> None:
        raise launchd.LaunchdError("still loaded")

    monkeypatch.setattr(launchd, "bootout", stuck)
    monkeypatch.setattr(processes, "pids_named", lambda name: [])
    monkeypatch.delenv(sharing.CLIENT_TAB_ENV, raising=False)

    status = command._records("share", False, machine.manifest, machine.platform, "launchctl")

    assert status == 1 and "records share stopped: still loaded" in capsys.readouterr().err


def test_share_refuses_a_link_to_somewhere_else(machine: Machine) -> None:
    shutil.rmtree(machine.linked)
    (machine.platform.home / "elsewhere").mkdir()
    machine.linked.symlink_to(machine.platform.home / "elsewhere")

    with pytest.raises(sharing.SharingError, match="a link to somewhere else"):
        machine.share()


def test_share_waits_for_no_update(machine: Machine) -> None:
    path = machine.platform.root / LOCK_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        with pytest.raises(sharing.SharingError, match="platform update is running"):
            machine.share()
    assert machine.calls == []


def test_share_leaves_a_failed_backup_before_any_move(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    before = _tree(machine.holder), _tree(machine.linked)
    failed = sharing.subprocess.CompletedProcess(["cp"], 1, stdout="", stderr="no space")
    monkeypatch.setattr(sharing.subprocess, "run", lambda *args, **kwargs: failed)

    with pytest.raises(sharing.SharingError, match="nothing moved: no space"):
        machine.share()

    assert (_tree(machine.holder), _tree(machine.linked)) == before


def test_preview_changes_nothing(machine: Machine) -> None:
    before = _tree(machine.platform.home)

    preview = sharing.preview_share(machine.manifest, machine.platform, find_claude=lambda: [])

    assert preview.refusals == [] and "entries to move" in preview.lines[1]
    assert _tree(machine.platform.home) == before and machine.calls == []


def test_check_names_a_link_that_no_longer_leads_to_the_records_and_share_mends_it(machine: Machine) -> None:
    machine.share()
    machine.linked.unlink()
    _write(machine.linked, {"-body/after.jsonl": "written apart\n"})

    assert "shared records broken" in sharing.problems(machine.platform)[0]
    machine.share()
    assert sharing.problems(machine.platform) == []
    assert (machine.holder / "-body/after.jsonl").read_text() == "written apart\n"


@pytest.mark.parametrize("direction", ["share", "unshare"])
def test_a_record_lost_in_the_move_is_counted_and_left_unfinished(
        machine: Machine, monkeypatch: pytest.MonkeyPatch, direction: str) -> None:
    if direction == "unshare":
        machine.share()
    real = Path.rename

    def losing(source: Path, target: Path) -> Path:
        moved = real(source, target)
        if target.name == "-work-only":
            (target / "w2.jsonl").unlink()
        return moved

    monkeypatch.setattr(Path, "rename", losing)
    with pytest.raises(sharing.SharingError, match=r"files after the move, expected .*\.claude-backup-"):
        getattr(machine, direction)()

    assert "shared records unfinished" in sharing.problems(machine.platform)[0]


def test_share_stops_at_a_backup_that_holds_fewer_files(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    before = _tree(machine.holder), _tree(machine.linked)
    real = sharing.subprocess.run

    def losing(command_line: list[str], **options: object) -> object:
        done = real(command_line, **options)
        (Path(command_line[-1]) / "-body/memory/MEMORY.md").unlink()
        return done

    monkeypatch.setattr(sharing.subprocess, "run", losing)
    with pytest.raises(sharing.SharingError, match="another number of files, nothing moved"):
        machine.share()

    assert (_tree(machine.holder), _tree(machine.linked)) == before


def test_unshare_gives_nothing_back_over_what_took_its_place(machine: Machine) -> None:
    machine.share()
    machine.linked.unlink()
    _write(machine.linked, {"-work-only/w2.jsonl": "written apart\n"})
    machine.calls.clear()
    before = _tree(machine.holder), _tree(machine.linked)

    with pytest.raises(sharing.SharingError, match="not giving back over it: -work-only"):
        machine.unshare()

    assert (_tree(machine.holder), _tree(machine.linked)) == before and machine.calls == []


def test_share_refuses_other_folders_than_the_records(machine: Machine) -> None:
    machine.share()
    _write(machine.platform.root, {"config/platform/cutover.toml": 'claude_config_dirs = ["~/.claude-work", "~/.claude"]\n'})
    machine.calls.clear()

    with pytest.raises(sharing.SharingError, match="the record names other folders"):
        machine.share()

    assert machine.calls == []


def test_share_takes_no_link_made_by_hand(machine: Machine) -> None:
    shutil.rmtree(machine.linked)
    machine.linked.symlink_to(machine.holder)

    with pytest.raises(sharing.SharingError, match="linked by hand"):
        machine.share()

    assert machine.calls == []


def test_unshare_gives_back_the_folders_permissions_and_times(machine: Machine) -> None:
    for folder in (machine.linked, machine.holder / "-body", machine.linked / "-body"):
        folder.chmod(0o750)
    machine.share()
    os.utime(machine.holder / "-body/empty-both", (1_000_000, 1_000_000))

    machine.unshare()

    assert machine.linked.stat().st_mode & 0o777 == 0o750
    assert (machine.linked / "-body").stat().st_mode & 0o777 == 0o750
    assert (machine.linked / "-body/empty-both").stat().st_mtime == 1_000_000


def test_share_refuses_one_entry_on_another_disk(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    real = Path.lstat

    def elsewhere(path: Path) -> os.stat_result:
        found = real(path)
        if path != machine.linked / "-work-only":
            return found
        values = list(found)
        values[2] += 1
        return os.stat_result(values)

    monkeypatch.setattr(Path, "lstat", elsewhere)
    with pytest.raises(sharing.SharingError, match="on another disk: -work-only"):
        machine.share()

    assert machine.calls == []


@pytest.mark.parametrize("direction", ["share", "unshare"])
def test_both_directions_refuse_a_client_they_cannot_stop(machine: Machine, direction: str) -> None:
    if direction == "unshare":
        machine.share()
    (machine.platform.home / "Library/LaunchAgents/com.example.client.plist").unlink()
    machine.calls.clear()

    with pytest.raises(sharing.SharingError, match="no plist to stop and start the client with"):
        getattr(machine, direction)()

    preview = getattr(sharing, f"preview_{direction}")(machine.manifest, machine.platform, find_claude=lambda: [])
    assert "no plist" in preview.refusals[0] and machine.calls == []


@pytest.mark.parametrize("direction", ["share", "unshare"])
def test_a_claude_opened_to_mend_a_killed_run_does_not_keep_the_client_stopped(machine: Machine, direction: str) -> None:
    machine.share()
    if direction == "unshare":
        machine.unshare()
    machine.loaded.discard("com.example.client")

    getattr(machine, direction)((41,))

    assert "com.example.client" in machine.loaded


def test_a_refusal_says_how_to_start_a_client_left_stopped(machine: Machine) -> None:
    machine.loaded.discard("com.example.client")

    with pytest.raises(sharing.SharingError, match="to start it: launchctl bootstrap .*com.example.client.plist"):
        machine.share((41,))


def test_the_command_refuses_a_terminal_of_the_client(
        machine: Machine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv(sharing.CLIENT_TAB_ENV, "ses_made_up")
    monkeypatch.setattr(processes, "pids_named", lambda name: [])

    status = command._records("share", False, machine.manifest, machine.platform, "launchctl")

    assert status == 1 and "a terminal of the client" in capsys.readouterr().err
    assert machine.calls == [] and not machine.linked.is_symlink()


def test_a_failed_command_names_what_it_left_half_done(
        machine: Machine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def refused(source: Path, target: Path) -> Path:
        raise PermissionError("not permitted")

    real = sharing_record.save_record

    def then_fail(root: Path, record: sharing_record.SharingRecord) -> None:
        real(root, record)
        monkeypatch.setattr(Path, "rename", refused)

    monkeypatch.delenv(sharing.CLIENT_TAB_ENV, raising=False)
    monkeypatch.setattr(processes, "pids_named", lambda name: [])
    monkeypatch.setattr(sharing_record, "save_record", then_fail)

    status = command._records("share", False, machine.manifest, machine.platform, "launchctl")

    assert status == 1 and "shared records unfinished" in capsys.readouterr().err


@pytest.mark.parametrize("text", ['{"stage": "shar', '{"stage": "shared", "from_a_later_version": 1}', "[]"])
def test_a_record_that_cannot_be_read_is_one_problem_and_stops_a_change(machine: Machine, text: str) -> None:
    _write(machine.platform.root, {sharing_record.RECORD_FILE: text})

    assert "shared records unknown: cannot read" in sharing.problems(machine.platform)[0]
    with pytest.raises(sharing.SharingError, match="cannot read"):
        machine.share()
    assert machine.calls == []


def test_check_says_nothing_on_a_machine_that_shared_nothing(machine: Machine) -> None:
    assert sharing.problems(machine.platform) == []


def test_the_process_table_counts_the_ancestors_pgrep_leaves_out() -> None:
    done = processes.subprocess.run(["ps", "-o", "comm=", "-p", str(os.getppid())], capture_output=True, text=True)

    assert os.getppid() in processes.pids_named(done.stdout.strip().rsplit("/", 1)[-1])


def test_the_process_table_reads_paths_with_spaces() -> None:
    table = "  12 /Applications/Some App/claude\n   3 claude\n  44 claude-helper\n  50 /bin/zsh\n"

    assert processes.named_in(table, "claude") == [3, 12]
