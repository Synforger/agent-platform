"""The memory guard against made-up memory readings and `sleep` processes the tests start themselves.

Nothing is killed and the machine's own processes are never signalled: every process stopped here is a `sleep` (or a
shell holding one) that a test started, and the memory it reacts to is a number the test gives.
"""
import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from agent_platform.memguard import MemoryGuard, _memory_guard
from agent_platform.memguard._internal import heavy_claims, held_bundle
from agent_platform.memguard._internal.memory_reading import MemoryReading

GB = 1024 ** 3
NORMAL = MemoryReading(pressure_level=1, available_bytes=4 * GB)
CRITICAL = MemoryReading(pressure_level=4, available_bytes=4 * GB)
LITTLE_FREE = MemoryReading(pressure_level=1, available_bytes=GB // 2)
WARNING = MemoryReading(pressure_level=2, available_bytes=1536 * 1024 ** 2)
RECOVERED = MemoryReading(pressure_level=1, available_bytes=2 * GB)
# Seconds past the gap between two actions and the time a stopped bundle is kept.
PAST_GAP_S = _memory_guard.ACTION_GAP_S + 1
PAST_HELD_S = _memory_guard.MIN_HELD_S + 1


class Machine:
    """The made-up memory and clock, and the `sleep` bundles started for the test."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.reading: MemoryReading | None = NORMAL
        self.now = 1000.0
        self.processes: list[subprocess.Popen] = []
        self.locked: frozenset[int] = frozenset()
        self.guard = self.new_guard()

    def new_guard(self) -> MemoryGuard:
        """A guard that reads this machine's made-up memory and clock."""
        return MemoryGuard(self.root, read_memory=lambda: self.reading, clock=lambda: self.now,
                           lock_holders=lambda _root: self.locked)

    def start(self, command: str, *, label: str, sid: str, started: str) -> int:
        """Start `sh -c command` in a group of its own, write its claim and return its id."""
        process = subprocess.Popen(["sh", "-c", command], start_new_session=True, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        self.processes.append(process)
        folder = self.root / heavy_claims.CLAIMS_DIR
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{process.pid}.json").write_text(json.dumps(
            {"pid": process.pid, "label": label, "sid": sid, "started": started}))
        return process.pid

    def look(self, reading: MemoryReading | None, *, after_s: float = PAST_HELD_S) -> None:
        """Let `after_s` seconds pass, then one look at `reading`."""
        self.now += after_s
        self.reading = reading
        self.guard.look()

    def log(self) -> list[dict]:
        """The lines of stopped.jsonl."""
        path = self.root / held_bundle.STATE_DIR / held_bundle.LOG_FILE
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def close(self) -> None:
        """Kill what the test started."""
        for process in self.processes:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()


@pytest.fixture()
def machine(tmp_path: Path):
    """A made-up machine; the processes it started are killed at the end."""
    made = Machine(tmp_path / "root")
    yield made
    made.close()


def is_stopped(pid: int) -> bool:
    """Whether the process is in the stopped state."""
    return subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip().startswith("T")


def wait_for(condition, what: str) -> None:
    """Wait for a shell to have started its children."""
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline, what
        time.sleep(0.05)


def test_a_critical_pressure_stops_the_newest_bundle_and_only_that_one(machine: Machine) -> None:
    older = machine.start("sleep 60 & wait", label="e2e", sid="ses_old", started="2026-12-20T03:00:00+09:00")
    newer = machine.start("sleep 60 & wait", label="pytest", sid="ses_new", started="2026-12-20T04:00:00+09:00")
    machine.look(CRITICAL)
    assert is_stopped(newer) and not is_stopped(older)
    assert machine.guard.held_roots() == [newer]
    machine.look(CRITICAL, after_s=PAST_GAP_S)
    assert is_stopped(older) and machine.guard.held_roots() == [newer, older]


def test_the_children_of_the_bundle_are_stopped_with_it(machine: Machine) -> None:
    root = machine.start("sleep 60 & sleep 61 & wait", label="e2e", sid="ses_a", started="2026-12-20T04:00:00+09:00")
    wait_for(lambda: len(_children(root)) == 2, "the shell to start its two sleeps")
    machine.look(CRITICAL)
    assert all(is_stopped(pid) for pid in [root, *_children(root)])
    assert machine.log()[0]["processes"] == 3


def test_each_stop_is_a_line_with_the_tab_the_label_and_why(machine: Machine) -> None:
    pid = machine.start("sleep 60 & wait", label="webkit e2e", sid="ses_abc", started="2026-12-20T04:00:00+09:00")
    machine.look(LITTLE_FREE)
    [line] = machine.log()
    assert (line["event"], line["pid"], line["label"], line["pwa_sid"]) == ("stop", pid, "webkit e2e", "ses_abc")
    assert line["reason"] == "available 512 MB, under 1024 MB" and line["pressure_level"] == 1


def test_a_warning_level_with_memory_to_spare_stops_nothing(machine: Machine) -> None:
    pid = machine.start("sleep 60 & wait", label="e2e", sid="ses_a", started="2026-12-20T04:00:00+09:00")
    machine.look(WARNING)
    assert not is_stopped(pid) and machine.log() == []


def test_no_second_stop_comes_before_the_gap_after_the_first(machine: Machine) -> None:
    older = machine.start("sleep 60 & wait", label="a", sid="ses_a", started="2026-12-20T03:00:00+09:00")
    newer = machine.start("sleep 60 & wait", label="b", sid="ses_b", started="2026-12-20T04:00:00+09:00")
    machine.look(CRITICAL)
    machine.look(CRITICAL, after_s=1)
    assert is_stopped(newer) and not is_stopped(older)


def test_the_oldest_stopped_bundle_goes_on_first_when_the_memory_has_recovered(machine: Machine) -> None:
    older = machine.start("sleep 60 & wait", label="a", sid="ses_a", started="2026-12-20T03:00:00+09:00")
    newer = machine.start("sleep 60 & wait", label="b", sid="ses_b", started="2026-12-20T04:00:00+09:00")
    machine.look(CRITICAL)
    machine.look(CRITICAL, after_s=PAST_GAP_S)
    machine.look(RECOVERED, after_s=PAST_HELD_S)
    assert not is_stopped(older) and is_stopped(newer)
    machine.look(RECOVERED, after_s=PAST_GAP_S)
    assert not is_stopped(newer) and machine.guard.held_roots() == []
    assert [(line["event"], line["pid"]) for line in machine.log()] == [
        ("stop", newer), ("stop", older), ("resume", older), ("resume", newer)]


def test_a_bundle_stays_stopped_while_the_memory_is_not_yet_calm(machine: Machine) -> None:
    pid = machine.start("sleep 60 & wait", label="a", sid="ses_a", started="2026-12-20T04:00:00+09:00")
    machine.look(CRITICAL)
    machine.look(WARNING, after_s=PAST_HELD_S)
    assert is_stopped(pid)
    machine.look(MemoryReading(pressure_level=1, available_bytes=GB + GB // 2), after_s=PAST_GAP_S)
    assert is_stopped(pid)
    machine.look(RECOVERED, after_s=PAST_GAP_S)
    assert not is_stopped(pid)


def test_a_bundle_just_stopped_is_not_let_go_whatever_the_memory_says(machine: Machine) -> None:
    pid = machine.start("sleep 60 & wait", label="a", sid="ses_a", started="2026-12-20T04:00:00+09:00")
    machine.look(CRITICAL)
    machine.look(RECOVERED, after_s=PAST_GAP_S)
    assert is_stopped(pid) and _memory_guard.MIN_HELD_S > PAST_GAP_S


def test_a_program_that_must_not_be_stopped_and_what_is_under_it_go_on_running(machine: Machine, tmp_path: Path) -> None:
    kept = tmp_path / "claude"
    kept.write_text("#!/bin/sh\nsleep 60\n")
    kept.chmod(0o755)
    pid = machine.start(f"{kept} & sleep 61 & wait", label="a", sid="ses_a", started="2026-12-20T04:00:00+09:00")
    wait_for(lambda: len(_children(pid)) == 2 and all(_children(child) or "claude" not in _command(child)
                                                      for child in _children(pid)), "the shell to start its two children")
    protected = next(child for child in _children(pid) if "claude" in _command(child))
    other = next(child for child in _children(pid) if child != protected)
    machine.look(CRITICAL)
    assert is_stopped(pid) and is_stopped(other)
    assert not is_stopped(protected) and not any(is_stopped(each) for each in _children(protected))


def test_the_process_that_holds_the_updates_lock_is_not_stopped(machine: Machine) -> None:
    pid = machine.start("sleep 60 & wait", label="a", sid="ses_a", started="2026-12-20T04:00:00+09:00")
    wait_for(lambda: len(_children(pid)) == 1, "the shell to start its sleep")
    [child] = _children(pid)
    machine.locked = frozenset({child})
    machine.look(CRITICAL)
    assert is_stopped(pid) and not is_stopped(child)


def test_a_claim_whose_command_is_gone_stops_nothing(machine: Machine) -> None:
    folder = machine.root / heavy_claims.CLAIMS_DIR
    folder.mkdir(parents=True)
    (folder / "2147483646.json").write_text(json.dumps({"pid": 2147483646, "label": "gone", "started": "2026-12-20T04:00:00+09:00"}))
    machine.look(CRITICAL)
    assert machine.log() == [] and machine.guard.held_roots() == []


def test_a_bundle_whose_processes_ended_while_stopped_is_forgotten_and_the_log_says_so(machine: Machine) -> None:
    pid = machine.start("sleep 60 & wait", label="a", sid="ses_a", started="2026-12-20T04:00:00+09:00")
    machine.look(CRITICAL)
    os.killpg(pid, signal.SIGKILL)
    machine.processes[0].wait()
    machine.look(NORMAL, after_s=PAST_GAP_S)
    assert machine.guard.held_roots() == [] and [line["event"] for line in machine.log()] == ["stop", "gone"]


def test_a_memory_that_cannot_be_read_changes_nothing(machine: Machine) -> None:
    pid = machine.start("sleep 60 & wait", label="a", sid="ses_a", started="2026-12-20T04:00:00+09:00")
    machine.look(CRITICAL)
    machine.look(None, after_s=PAST_HELD_S)
    assert is_stopped(pid) and machine.guard.held_roots() == [pid]


def test_a_guard_that_starts_lets_go_of_what_the_last_one_left_stopped(machine: Machine) -> None:
    pid = machine.start("sleep 60 & wait", label="a", sid="ses_a", started="2026-12-20T04:00:00+09:00")
    machine.look(CRITICAL)
    assert is_stopped(pid)
    successor = machine.new_guard()
    successor.adopt_left_over()
    assert successor.held_roots() == [pid]
    successor.resume_all("memguard ended")
    assert not is_stopped(pid) and machine.log()[-1]["event"] == "resume"
    assert held_bundle.load_held(machine.root) == []


def test_a_process_that_took_over_a_stopped_id_is_not_signalled(machine: Machine) -> None:
    pid = machine.start("sleep 60 & wait", label="a", sid="ses_a", started="2026-12-20T04:00:00+09:00")
    machine.look(CRITICAL)
    saved = held_bundle.load_held(machine.root)
    other = saved[0].__class__(root_pid=saved[0].root_pid, label="a", sid="ses_a", started_at=0.0,
                               members={pid: "Mon Jan  1 00:00:00 2001"})
    held_bundle.save_held(machine.root, [other])
    os.killpg(pid, signal.SIGCONT)
    successor = machine.new_guard()
    successor.adopt_left_over()
    assert successor.held_roots() == []


def _children(pid: int) -> list[int]:
    """The ids of the processes whose parent is `pid`."""
    out = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout
    return [int(word) for word in out.split()]


def _command(pid: int) -> str:
    """The command line of a process."""
    return subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
