"""The timing log of `platform update`: a line a run in state/platform/logs/update-timing.jsonl with the seconds of each
stage of each repository, whether the run did something or not, and that the log `update.out` is left as it was."""
import json
import time
from pathlib import Path

import pytest

from agent_platform.update import lock as update_lock, timing_log, update
from agent_platform.update._internal import gate
from agent_platform.update._internal.timeline import Timeline
from conftest import git
from tool_checkout import Made, made  # noqa: F401  (the fixture)

GITHUB = "git@github.com:Synforger/tool.git"
GREEN = ("test", "completed", "success")


def timing_lines(made: Made) -> list[dict]:
    """The lines of the timing log, as the runs wrote them."""
    path = made.platform.root / timing_log.TIMING_FILE
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def stage_names(line: dict, repo: str | None) -> list[str]:
    """The names of the stages of one repository (None: the ones of no repository) in a line, in the order they ran."""
    return [each["stage"] for each in line["stages"] if each["repo"] == repo]


def test_a_run_that_pulls_writes_one_line_with_the_seconds_of_every_stage_of_the_repository(made: Made) -> None:
    made.declare(require_ci=True, url=GITHUB)
    made.ci(GREEN)
    made.push({"backend/app.py": "a = 2\n"})
    lines, failures = made.run()
    assert failures == 0 and [line.split()[0] for line in lines] == ["pulled", "prepare", "restart"]
    written = timing_lines(made)
    assert len(written) == 1
    line = written[0]
    assert set(line) == {"at", "total_s", "stages"} and line["total_s"] >= 0
    assert stage_names(line, "tool") == ["inspect", "fetch", "gate", "move", "prepare", "hold", "restart"]
    assert stage_names(line, None) == ["lock", "reload", "rotate"]
    assert all(set(each) == {"repo", "stage", "s"} and each["s"] >= 0 for each in line["stages"])
    assert line["total_s"] >= max(each["s"] for each in line["stages"])


def test_a_run_that_does_nothing_still_counts_the_fetch_of_each_repository_and_says_nothing_in_the_log(made: Made) -> None:
    made.declare(require_ci=True, url=GITHUB)
    assert made.run() == ([], 0)
    assert update.with_seconds([], [], 1.0) == []
    written = timing_lines(made)
    assert len(written) == 1
    assert stage_names(written[0], "tool") == ["inspect", "fetch"]
    assert stage_names(written[0], None) == ["lock", "reload", "rotate"]


def test_each_run_adds_a_line_after_the_ones_of_the_runs_before(made: Made) -> None:
    made.run()
    made.push({"docs/use.md": "use it\n"})
    made.run()
    made.run()
    assert [stage_names(line, "tool")[:2] for line in timing_lines(made)] == [["inspect", "fetch"]] * 3
    assert "move" in stage_names(timing_lines(made)[1], "tool") and "move" not in stage_names(timing_lines(made)[2], "tool")


def test_a_fetch_that_fails_is_still_counted(made: Made) -> None:
    git("remote", "set-url", "origin", str(made.checkout.parent / "nowhere.git"), cwd=made.checkout)
    lines, _ = made.run()
    assert lines[0].startswith("skip")
    assert stage_names(timing_lines(made)[0], "tool") == ["inspect", "fetch"]


def test_a_run_that_finds_another_update_running_writes_no_line(made: Made) -> None:
    with update_lock.hold(made.platform):
        lines, failures = made.run()
    assert lines == ["skip    another update is running"] and failures == 0
    assert timing_lines(made) == []


def test_a_log_that_cannot_be_written_is_a_line_and_a_failure_and_stops_nothing(made: Made) -> None:
    (made.platform.root / timing_log.TIMING_FILE).mkdir(parents=True)
    made.push({"docs/use.md": "use it\n"})
    lines, failures = made.run()
    assert failures == 1 and lines[0].startswith("pulled") and lines[-1].startswith(f"failed  {timing_log.TIMING_FILE}")
    assert made.head(made.checkout) == made.head(made.upstream)


def test_past_its_size_the_log_is_cut_as_the_services_logs_are_and_the_oldest_lines_go(
        made: Made, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(timing_log, "MAX_TIMING_BYTES", 1)
    monkeypatch.setattr(timing_log, "KEPT_PIECES", 2)
    for _ in range(4):
        made.run()
    path = made.platform.root / timing_log.TIMING_FILE
    pieces = [path, path.with_name(path.name + ".1"), path.with_name(path.name + ".2")]
    assert all(len(piece.read_text().splitlines()) == 1 for piece in pieces)
    assert not path.with_name(path.name + ".3").exists()


def test_a_stage_is_measured_also_when_it_raises_and_its_seconds_stay_when_the_lines_are_replaced() -> None:
    ticks = iter([0.0, 1.0, 3.5, 4.0, 4.0, 9.0, 9.0])
    timeline = Timeline(clock=lambda: next(ticks))
    with timeline.measure("tool", "fetch"):
        pass
    with pytest.raises(ValueError):
        with timeline.measure(None, "reload"):
            raise ValueError("stop")
    timeline.replace_with(["failed  x"])
    assert [(each.repo, each.stage, each.seconds) for each in timeline.stage_times] == [
        ("tool", "fetch", 2.5), (None, "reload", 0.0)]


def test_the_stages_of_a_repository_that_failed_are_added_with_its_timeline() -> None:
    ticks = iter(range(100))
    run, made_by_repo = Timeline(clock=lambda: next(ticks)), Timeline(clock=lambda: next(ticks))
    with made_by_repo.measure("tool", "fetch"):
        pass
    made_by_repo.replace_with(["failed  tool"])
    run.add_all(made_by_repo)
    assert [(each.repo, each.stage) for each in run.stage_times] == [("tool", "fetch")]
    assert run.lines == ["failed  tool"]


def test_the_log_is_in_the_folder_of_the_log_of_the_last_failed_check() -> None:
    assert Path(timing_log.TIMING_FILE).parent == Path(gate.FAILURE_LOG).parent


@pytest.mark.skipif(not gate.command_cost.timed(("x",)) != ("x",), reason="/usr/bin/time -l is read on macOS")
def test_the_verify_stage_of_a_line_carries_the_cost_of_its_commands(made: Made) -> None:
    made.declare(verify=(("sh", "-c", "sleep 0.2"),))
    made.push({"backend/app.py": "a = 2\n"})
    made.run()
    [line] = timing_lines(made)
    verify = next(each for each in line["stages"] if each["repo"] == "tool" and each["stage"] == "verify")
    assert verify["max_rss_mb"] > 0 and verify["user_s"] >= 0 and verify["sys_s"] >= 0
    other = [each for each in line["stages"] if each["stage"] != "verify"]
    assert all("max_rss_mb" not in each for each in other)


def test_a_run_given_the_front_seconds_writes_them_in_its_line_and_a_run_not_given_them_writes_none(made: Made) -> None:
    front = timing_log.FrontTime(process_s=timing_log.seconds_since_process_start(time.time()), import_s=0.25, load_s=0.5)
    made.run()
    update.update(made.manifest, made.platform, launchctl=str(made.launchctl), gh=str(made.gh), front=front)
    without, with_front = timing_lines(made)
    assert "front" not in without
    assert set(with_front["front"]) == {"process_s", "import_s", "load_s"}
    assert with_front["front"]["import_s"] == 0.25 and with_front["front"]["load_s"] == 0.5
    assert all(isinstance(value, (int, float)) and value >= 0 for value in with_front["front"].values())


def test_the_seconds_since_the_process_started_are_a_number_that_is_not_negative_and_not_a_guess_when_ps_is_gone(
        monkeypatch: pytest.MonkeyPatch) -> None:
    assert 0 <= timing_log.seconds_since_process_start(time.time()) < 3600
    monkeypatch.setattr(timing_log, "PS", "/nonexistent/ps")
    assert timing_log.seconds_since_process_start(time.time()) is None


def test_a_front_whose_process_start_cannot_be_read_is_written_as_null_not_as_zero(made: Made) -> None:
    front = timing_log.FrontTime(process_s=None, import_s=0.1, load_s=0.2)
    update.update(made.manifest, made.platform, launchctl=str(made.launchctl), gh=str(made.gh), front=front)
    assert timing_lines(made)[0]["front"] == {"process_s": None, "import_s": 0.1, "load_s": 0.2}
