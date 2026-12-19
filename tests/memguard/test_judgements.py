"""The calculations of the memory guard: when memory is short, who descends from whom, what a claim says."""
import json
from pathlib import Path

from agent_platform.memguard._internal import heavy_claims, process_table, thresholds
from agent_platform.memguard._internal.memory_reading import MemoryReading
from agent_platform.memguard._internal.process_table import ProcessInfo

GB = 1024 ** 3


def test_level_4_or_under_1_gb_is_short_and_level_1_with_2_gb_is_calm() -> None:
    assert thresholds.stop_reason(MemoryReading(4, 8 * GB)) == "pressure level 4"
    assert thresholds.stop_reason(MemoryReading(1, GB - 1)).startswith("available")
    assert thresholds.stop_reason(MemoryReading(2, GB)) is None
    assert thresholds.resume_reason(MemoryReading(1, 2 * GB)) is not None
    assert thresholds.resume_reason(MemoryReading(1, 2 * GB - 1)) is None
    assert thresholds.resume_reason(MemoryReading(2, 8 * GB)) is None


def test_ps_lines_are_read_with_the_start_time_and_the_whole_command() -> None:
    line = " 1234  1 Sun Dec 20 04:29:00 2026 node /x/pnpm.cjs install --frozen"
    assert process_table._parse(line) == ProcessInfo(1234, 1, "Sun Dec 20 04:29:00 2026", "node /x/pnpm.cjs install --frozen")
    assert process_table._parse("PID PPID") is None


def test_the_programs_never_stopped_are_named_by_the_first_two_words_of_the_command() -> None:
    for command in ("claude --resume", "/usr/local/bin/tmux new", "caffeinate -i", "node /a/b/pnpm.cjs i", "pnpm build"):
        assert process_table.is_protected(command), command
    for command in ("sleep 60", "python3 -m pytest tests/claude", "node /x/playwright test"):
        assert not process_table.is_protected(command), command


def test_a_subtree_leaves_out_a_protected_process_and_all_under_it() -> None:
    table = [ProcessInfo(10, 1, "t", "python run.py"), ProcessInfo(11, 10, "t", "pnpm test"), ProcessInfo(12, 11, "t", "node x"),
             ProcessInfo(13, 10, "t", "chrome"), ProcessInfo(14, 13, "t", "chrome helper"), ProcessInfo(20, 1, "t", "other"),
             ProcessInfo(15, 10, "t", "locker")]
    ids = [info.pid for info in process_table.subtree(table, 10, protected_pids=frozenset({15}))]
    assert ids == [10, 13, 14]
    assert process_table.subtree(table, 99, protected_pids=frozenset()) == []


def test_a_claim_is_read_with_the_tab_either_key_names_and_a_fallback_for_a_missing_label(tmp_path: Path) -> None:
    folder = tmp_path / heavy_claims.CLAIMS_DIR
    folder.mkdir(parents=True)
    (folder / "7.json").write_text(json.dumps({"pid": 7, "sid": "ses_a", "label": "e2e", "started": "2026-12-20T04:00:00+09:00"}))
    (folder / "8.json").write_text(json.dumps({"pid": 8, "pwa_sid": "ses_b", "parallel": 2, "started": "not a time"}))
    (folder / "9.json").write_text("{")
    (folder / "10.json").write_text(json.dumps({"parallel": 2}))
    by_pid = {claim.pid: claim for claim in heavy_claims.read_claims(tmp_path)}
    assert sorted(by_pid) == [7, 8]
    assert (by_pid[7].label, by_pid[7].sid) == ("e2e", "ses_a")
    assert (by_pid[8].label, by_pid[8].sid) == ("pid 8", "ses_b") and by_pid[8].started_at > 0
