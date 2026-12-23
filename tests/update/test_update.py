"""`platform update` against a made-up remote and a made-up launchctl: what moves, what runs, what waits."""
import dataclasses
import subprocess
import re

from agent_platform.core.manifest import ServiceEntry
from agent_platform.update import update
from conftest import git
from tool_checkout import Made, made  # noqa: F401  (the fixture)


def test_nothing_new_does_nothing_and_says_nothing(made: Made) -> None:
    assert made.run() == ([], 0)
    assert made.record()["owed"] == []
    assert not made.built.exists()


def test_a_backend_change_is_pulled_built_and_restarts_only_the_resident_service(made: Made) -> None:
    made.push({"backend/app.py": "a = 2\n"})
    lines, failures = made.run()
    assert failures == 0
    assert made.head(made.checkout) == made.head(made.upstream)
    assert made.built.read_text() == "built\n"
    assert len(made.restarts()) == 1 and made.restarts()[0].endswith("/Library/LaunchAgents/com.example.tool.plist")
    assert lines[-1] == "restart com.example.tool"


def test_a_change_outside_the_restart_paths_is_built_without_a_restart(made: Made) -> None:
    made.push({"docs/use.md": "use it\n"})
    made.run()
    assert made.built.read_text() == "built\n"
    assert made.restarts() == []


def test_a_restart_waits_while_the_tool_is_busy_and_happens_on_a_later_run(made: Made) -> None:
    made.busy.touch()
    made.push({"backend/app.py": "a = 3\n"})
    lines, failures = made.run()
    assert failures == 0 and lines[-1].startswith("held")
    assert made.record()["owed"] == ["restart"]
    assert made.restarts() == []
    made.busy.unlink()
    assert made.run() == (["restart com.example.tool"], 0)
    assert made.record()["owed"] == []


def test_a_failed_build_is_counted_kept_and_done_again_on_the_next_run(made: Made) -> None:
    made.broken.touch()
    made.push({"backend/app.py": "a = 4\n"})
    lines, failures = made.run()
    assert failures == 1 and lines[-1].startswith("failed  tools/tool: prepare tool")
    assert made.record()["owed"] == ["prepare", "restart"] and made.record()["error"]
    made.broken.unlink()
    assert made.run()[1] == 0
    assert made.built.read_text() == "built\n" and len(made.restarts()) == 1
    assert made.record() | {"checked_at": ""} == {"owed": [], "error": None, "fetch_failures": 0, "checked_at": "",
                                                  "applied": made.head(made.checkout)}


def test_a_service_that_does_not_come_back_is_a_failure(made: Made) -> None:
    made.down.touch()
    made.push({"backend/app.py": "a = 5\n"})
    lines, failures = made.run()
    assert failures == 1 and "not running" in lines[-1]
    assert made.record()["owed"] == ["restart"]


def test_a_checkout_with_local_changes_or_on_another_branch_is_left_alone(made: Made) -> None:
    made.push({"backend/app.py": "a = 6\n"})
    before = made.head(made.checkout)
    (made.checkout / "backend/app.py").write_text("edited here\n")
    assert made.run() == (["skip    tools/tool: local changes"], 0)
    git("checkout", "-q", "--", ".", cwd=made.checkout)
    git("checkout", "-q", "-b", "feature/x", cwd=made.checkout)
    assert made.run() == (["skip    tools/tool: on feature/x, not develop"], 0)
    assert made.head(made.checkout) == before


def test_a_fetch_that_fails_is_a_failure_only_after_three_runs_in_a_row(made: Made) -> None:
    git("remote", "set-url", "origin", str(made.checkout.parent / "nowhere.git"), cwd=made.checkout)
    for run in range(1, update.FETCH_FAILURES_ALLOWED):
        lines, failures = made.run()
        assert failures == 0 and lines[0].endswith("(tried again next run)")
        assert made.record()["fetch_failures"] == run
    lines, failures = made.run()
    assert failures == 1 and lines[0].endswith(f"({update.FETCH_FAILURES_ALLOWED} runs in a row)")
    git("remote", "set-url", "origin", made.url, cwd=made.checkout)
    assert made.run() == ([], 0)
    assert made.record()["fetch_failures"] == 0


def test_runs_that_fail_in_different_ways_still_count_as_a_streak_and_each_kind_is_named(made: Made) -> None:
    git("remote", "set-url", "origin", "ssh://127.0.0.1:1/nowhere.git", cwd=made.checkout)
    lines, _ = made.run()
    assert lines[0].startswith("skip    tools/tool: fetch failed (connection):")
    first = made.record()
    assert first["fetch_kind"] == "connection" and first["fetch_failures"] == 1
    made.run()
    assert made.record()["fetch_failures"] == 2 and made.record()["fetch_failing_since"] == first["fetch_failing_since"]
    git("remote", "set-url", "origin", str(made.checkout.parent / "nowhere.git"), cwd=made.checkout)
    lines, _ = made.run()
    assert lines[0].endswith("(3 runs in a row)") and "fetch failed (other)" in lines[0]
    assert made.record()["fetch_failures"] == 3 and made.record()["fetch_kind"] == "other"
    assert made.record()["fetch_kinds"] == {"connection": 2, "other": 1}


def test_a_restart_waits_while_the_service_itself_says_it_is_busy(made: Made) -> None:
    own = ServiceEntry(label="com.example.tool", tool="tool", working_directory="{root}", program=("true",),
                       logs="{root}/x", keep_alive=True, hold_restart=("test", "-e", str(made.busy)))
    repo = dataclasses.replace(made.manifest.repos[0], hold_restart=())
    made.manifest = dataclasses.replace(made.manifest, repos=(repo,), services=(own,))
    made.busy.touch()
    made.push({"backend/app.py": "a = 7\n"})
    lines, failures = made.run()
    assert failures == 0 and lines[-1].startswith("held    tools/tool")
    assert made.restarts() == [] and made.record()["owed"] == ["restart"]


def test_a_hold_command_that_cannot_be_started_counts_as_busy(made: Made) -> None:
    repo = dataclasses.replace(made.manifest.repos[0], hold_restart=("/nowhere/not-a-command",))
    made.manifest = dataclasses.replace(made.manifest, repos=(repo,))
    made.push({"backend/app.py": "a = 8\n"})
    lines, failures = made.run()
    assert failures == 0 and lines[-1].startswith("held    tools/tool") and made.restarts() == []


def test_a_checkout_pulled_by_hand_gets_the_steps_of_its_move_on_the_next_run(made: Made) -> None:
    assert made.run() == ([], 0)
    before = made.head(made.checkout)
    made.push({"backend/app.py": "a = 10\n"})
    git("pull", "-q", "--ff-only", cwd=made.checkout)
    lines, failures = made.run()
    assert failures == 0
    assert lines[0] == f"caught  tools/tool {before[:7]}..{made.head(made.checkout)[:7]} moved outside the update (1 files)"
    assert made.built.read_text() == "built\n"
    assert len(made.restarts()) == 1 and lines[-1] == "restart com.example.tool"
    assert made.record()["applied"] == made.head(made.checkout)
    assert made.run() == ([], 0)


def test_a_hand_pull_before_anything_was_recorded_is_not_guessed_at(made: Made) -> None:
    made.push({"backend/app.py": "a = 11\n"})
    git("pull", "-q", "--ff-only", cwd=made.checkout)
    assert made.run() == ([], 0)
    assert made.restarts() == [] and made.record()["applied"] == made.head(made.checkout)


def test_a_step_whose_command_is_missing_is_a_failure_kept_for_the_next_run(made: Made) -> None:
    repo = dataclasses.replace(made.manifest.repos[0], prepare=("/nowhere/not-a-command",))
    made.manifest = dataclasses.replace(made.manifest, repos=(repo,))
    made.push({"backend/app.py": "a = 9\n"})
    lines, failures = made.run()
    assert failures == 1 and lines[-1].startswith("failed  tools/tool:")
    assert made.record()["owed"] == ["prepare", "restart"]


def test_a_move_to_the_commit_behind_a_running_head_builds_and_restarts_as_any_move_does(made: Made) -> None:
    made.declare(require_ci=True, url="git@github.com:Synforger/tool.git")
    made.push({"backend/app.py": "a = 12\n"})
    green = made.head(made.upstream)
    made.push({"docs/use.md": "use more\n"})
    head = made.head(made.upstream)
    for commit, status, conclusion in ((head, "in_progress", None), (green, "completed", "success")):
        (made.ci_answer.parent / f"ci-{commit}.json").write_text(
            '{"check_runs": [{"name": "test", "status": "%s", "conclusion": %s}]}'
            % (status, '"success"' if conclusion else "null"))
    lines, failures = made.run()
    assert failures == 0 and made.head(made.checkout) == green
    assert made.built.read_text() == "built\n" and len(made.restarts()) == 1 and lines[-1] == "restart com.example.tool"


def test_every_line_of_the_log_ends_with_the_seconds_of_its_stage_and_a_last_line_gives_the_whole_run(made: Made) -> None:
    made.push({"backend/app.py": "a = 2\n"})
    seconds: list[float] = []
    lines, failures = update.update(made.manifest, made.platform, launchctl=str(made.launchctl), gh=str(made.gh),
                                    seconds=seconds)
    assert failures == 0 and [line.split()[0] for line in lines] == ["pulled", "prepare", "restart"]
    assert len(seconds) == len(lines) and all(took >= 0 for took in seconds)
    stamped = update.with_seconds(lines, seconds, 12.34)
    assert all(re.search(r" \(\d+\.\ds\)$", line) for line in stamped)
    assert stamped[:3] == [f"{line} ({took:.1f}s)" for line, took in zip(lines, seconds)]
    assert stamped[-1] == "total   platform update (12.3s)"
    assert update.with_seconds([], [], 1.0) == []


def test_a_restart_takes_the_service_out_and_loads_it_again_only_after_the_old_process_has_ended(made: Made) -> None:
    old = subprocess.run(["sh", "-c", "sleep 3 & echo $!"], capture_output=True, text=True).stdout.strip()
    made.old_pid.write_text(old)
    made.push({"backend/app.py": "a = 2\n"})
    lines, failures = made.run()
    assert failures == 0 and lines[-1] == "restart com.example.tool"
    assert "old-process-alive" not in made.calls()
    calls = [call.split()[0] for call in made.calls() if call.split()[0] in ("bootout", "bootstrap")]
    assert calls == ["bootout", "bootstrap"] and not any(call.startswith("kickstart") for call in made.calls())


def test_a_service_that_will_not_leave_is_a_failure_and_nothing_is_loaded_over_it(made: Made, monkeypatch) -> None:
    monkeypatch.setattr(update, "RESTART_STOP_WAIT_S", 0.3)
    made.stuck.touch()
    made.push({"backend/app.py": "a = 2\n"})
    lines, failures = made.run()
    assert failures == 1 and "still loaded" in lines[-1]
    assert made.restarts() == [] and made.record()["owed"] == ["restart"]


def _with_engine(made: Made, **fields) -> None:
    """Give the made-up tool a second resident service that has its own `restart_on` and `prepare`."""
    engine = dataclasses.replace(made.manifest.services[0], label="com.example.engine", restart_on=("engines/",), **fields)
    made.manifest = dataclasses.replace(made.manifest, services=(*made.manifest.services, engine))


def test_a_service_with_its_own_paths_is_left_running_by_a_change_of_the_tool(made: Made) -> None:
    _with_engine(made)
    made.push({"backend/app.py": "a = 2\n"})
    assert made.run()[1] == 0
    assert [call.rsplit("/", 1)[-1] for call in made.restarts()] == ["com.example.tool.plist"]


def test_a_change_of_a_services_own_paths_prepares_it_in_the_checkout_and_restarts_only_it(made: Made) -> None:
    _with_engine(made, prepare=("sh", "-c", 'cp engines/main.txt "{root}/compiled.txt"'))
    made.push({"engines/main.txt": "new\n"})
    lines, failures = made.run()
    assert failures == 0 and lines[-1] == "restart com.example.engine"
    assert (made.platform.root / "compiled.txt").read_text() == "new\n"
    assert [call.rsplit("/", 1)[-1] for call in made.restarts()] == ["com.example.engine.plist"]


def test_a_service_whose_prepare_fails_keeps_running_and_is_tried_again(made: Made) -> None:
    _with_engine(made, prepare=("test", "-e", "{root}/compiler"))
    made.push({"engines/main.txt": "new\n", "backend/app.py": "a = 2\n"})
    lines, failures = made.run()
    assert failures == 1 and "prepare com.example.engine" in lines[-1]
    assert [call.rsplit("/", 1)[-1] for call in made.restarts()] == ["com.example.tool.plist"]
    assert made.record()["owed"] == ["service:com.example.engine"]
    (made.platform.root / "compiler").touch()
    assert made.run()[1] == 0
    assert made.record()["owed"] == [] and made.restarts()[-1].endswith("com.example.engine.plist")


def test_a_step_owed_to_a_service_no_longer_declared_is_dropped(made: Made) -> None:
    _with_engine(made, prepare=("false",))
    made.push({"engines/main.txt": "new\n"})
    assert made.run()[1] == 1
    made.manifest = dataclasses.replace(made.manifest, services=made.manifest.services[:-1])
    assert made.run() == ([], 0)
    assert made.record()["owed"] == [] and made.restarts() == []
