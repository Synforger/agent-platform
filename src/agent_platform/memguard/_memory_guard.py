"""The memory guard: it watches the machine's memory and stops the newest heavy bundles when it runs short, then lets them go on.

Called by `platform memguard`, which launchd keeps running. Every few seconds it reads the memory pressure level and the
available memory without starting a process. At pressure level 4 or under 1 GB available it sends SIGSTOP to the
processes of the newest heavy bundle, one bundle at a time; at level 1 with 2 GB or more available it sends SIGCONT to the
oldest stopped bundle. A bundle is the command of a claim in heavy-claims/ and the processes under it. Nothing is killed.
Each stop and resume is a line in state/platform/memguard/stopped.jsonl, with the tab and label, so that a run the wall
clock cut off can be read as stopped and run again. When the guard ends it lets everything go on.
"""
import os
import signal
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from agent_platform.memguard._internal import heavy_claims, held_bundle, process_table, thresholds, update_lock_holder
from agent_platform.memguard._internal.heavy_claims import HeavyClaim
from agent_platform.memguard._internal.held_bundle import HeldBundle
from agent_platform.memguard._internal.memory_reading import MemoryReading
from agent_platform.memguard._internal.memory_reading import read as read_memory_now
from agent_platform.memguard._internal.process_table import ProcessInfo

LOOK_INTERVAL_S = 3.0
# After a stop or a resume the memory needs time to show it; no second one before this has passed.
ACTION_GAP_S = 15.0
# A bundle that was just stopped is not let go again before this, whatever the memory says.
MIN_HELD_S = 30.0


class MemoryGuard:
    """Stops and resumes heavy bundles by the machine's memory. The readers and the signal are arguments, so that a test
    can give the memory and see what is signalled."""

    def __init__(self, root: Path, *,
                 read_memory: Callable[[], MemoryReading | None] = read_memory_now,
                 read_claims: Callable[[Path], list[HeavyClaim]] = heavy_claims.read_claims,
                 list_processes: Callable[[], list[ProcessInfo]] = process_table.list_processes,
                 lock_holders: Callable[[Path], frozenset[int]] = update_lock_holder.holder_pids,
                 send_signal: Callable[[int, int], bool] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._root = root
        self._read_memory = read_memory
        self._read_claims = read_claims
        self._list_processes = list_processes
        self._lock_holders = lock_holders
        self._send_signal = send_signal or _send
        self._clock = clock
        self._held: list[HeldBundle] = []
        self._last_action_at: float | None = None
        self._last_stop_at: float | None = None
        self._ended = threading.Event()

    def run(self) -> None:
        """Look at the memory every LOOK_INTERVAL_S until SIGTERM or SIGINT, then let every stopped bundle go on."""
        signal.signal(signal.SIGTERM, lambda *_: self._ended.set())
        signal.signal(signal.SIGINT, lambda *_: self._ended.set())
        self.adopt_left_over()
        try:
            while not self._ended.is_set():
                self.look()
                self._ended.wait(LOOK_INTERVAL_S)
        finally:
            self.resume_all("memguard ended")

    def adopt_left_over(self) -> None:
        """Take over the bundles the last guard left stopped, so that this one lets them go on; the ones whose processes
        are gone are dropped."""
        self._held = self._alive(held_bundle.load_held(self._root), self._list_processes())
        self._save()
        self._last_stop_at = self._clock() if self._held else None

    def look(self) -> None:
        """One look at the memory: stop the newest bundle when it is short, let the oldest stopped one go when it has recovered."""
        reading = self._read_memory()
        if reading is None:
            return
        self._drop_ended()
        now = self._clock()
        if self._last_action_at is not None and now - self._last_action_at < ACTION_GAP_S:
            return
        reason = thresholds.stop_reason(reading)
        if reason is not None:
            self._stop_newest(reading, reason)
            return
        reason = thresholds.resume_reason(reading)
        recovered = self._last_stop_at is None or now - self._last_stop_at >= MIN_HELD_S
        if reason is not None and self._held and recovered:
            self._resume_oldest(reading, reason)

    def resume_all(self, reason: str) -> None:
        """Let every stopped bundle go on, oldest first."""
        for bundle in sorted(self._held, key=lambda each: each.started_at):
            self._resume(bundle, reason, reading=None)

    def held_roots(self) -> list[int]:
        """The ids of the claims' commands whose bundles are stopped now, oldest stop first."""
        return [bundle.root_pid for bundle in self._held]

    def _stop_newest(self, reading: MemoryReading, reason: str) -> None:
        """Stop the newest claim's bundle that is not stopped and has something to stop; one bundle."""
        stopped_roots = {bundle.root_pid for bundle in self._held}
        processes = self._list_processes()
        protected = self._lock_holders(self._root) | {os.getpid(), os.getppid()}
        for claim in sorted(self._read_claims(self._root), key=lambda each: each.started_at, reverse=True):
            if claim.pid in stopped_roots:
                continue
            members = process_table.subtree(processes, claim.pid, protected_pids=protected)
            done = [info for info in members if self._send_signal(info.pid, signal.SIGSTOP)]
            if not done:
                continue
            bundle = HeldBundle(root_pid=claim.pid, label=claim.label, sid=claim.sid, started_at=claim.started_at,
                                members={info.pid: info.started for info in done})
            self._held.append(bundle)
            self._last_action_at = self._last_stop_at = self._clock()
            self._save()
            self._log("stop", bundle, reason, reading)
            return

    def _resume_oldest(self, reading: MemoryReading, reason: str) -> None:
        """Let the stopped bundle whose claim began first go on."""
        self._resume(min(self._held, key=lambda each: each.started_at), reason, reading=reading)

    def _resume(self, bundle: HeldBundle, reason: str, *, reading: MemoryReading | None) -> None:
        """Send SIGCONT to the processes of the bundle that are still the ones that were stopped, and forget the bundle."""
        current = {info.pid: info.started for info in self._list_processes()}
        for pid, started in bundle.members.items():
            if current.get(pid) == started:
                self._send_signal(pid, signal.SIGCONT)
        self._held.remove(bundle)
        self._last_action_at = self._clock()
        self._save()
        self._log("resume", bundle, reason, reading)

    def _drop_ended(self) -> None:
        """Forget the stopped bundles whose processes have all ended, saying so in the log. Nothing is listed while nothing
        is stopped, so a guard with nothing to do starts no process."""
        if not self._held:
            return
        alive = self._alive(self._held, self._list_processes())
        for bundle in [each for each in self._held if each not in alive]:
            self._held.remove(bundle)
            self._log("gone", bundle, "every process of the bundle ended while stopped", None)
        self._save()

    def _alive(self, bundles: list[HeldBundle], processes: list[ProcessInfo]) -> list[HeldBundle]:
        """The bundles with a process that is still the one that was stopped."""
        current = {info.pid: info.started for info in processes}
        return [each for each in bundles if any(current.get(pid) == started for pid, started in each.members.items())]

    def _save(self) -> None:
        """Write what is stopped; a list that cannot be written is not worth stopping the guard for, the log has the stops."""
        try:
            held_bundle.save_held(self._root, self._held)
        except OSError:
            # The stops are in the log; only a restart of the guard would miss them.
            pass

    def _log(self, event: str, bundle: HeldBundle, reason: str, reading: MemoryReading | None) -> None:
        """Add the line of a stop, a resume or a bundle that ended."""
        line = {"at": datetime.now().astimezone().isoformat(timespec="seconds"), "event": event, "pid": bundle.root_pid,
                "label": bundle.label, "pwa_sid": bundle.sid, "processes": len(bundle.members), "reason": reason}
        if reading is not None:
            line["pressure_level"] = reading.pressure_level
            line["available_mb"] = reading.available_bytes // 1024 ** 2
        held_bundle.append_log(self._root, line)


def _send(pid: int, number: int) -> bool:
    """Send a signal; whether the process took it (one that is gone or not ours does not)."""
    try:
        os.kill(pid, number)
    except (ProcessLookupError, PermissionError):
        return False
    return True
