"""What `platform check` says about what `platform update` recorded."""
import dataclasses
from datetime import datetime, timedelta
from pathlib import Path

from agent_platform.check import check
from agent_platform.check._internal import update_lines
from agent_platform.core.manifest import Manifest, RepoEntry
from agent_platform.core.platform import Platform
from agent_platform.update import record

NOW = datetime.fromisoformat("2026-11-16T12:00:00+09:00")


def _ago(days: int) -> str:
    return (NOW - timedelta(days=days)).isoformat(timespec="seconds")


def test_a_service_waiting_for_a_person_is_named_with_its_days_and_the_command_to_run() -> None:
    entry = {"state": "waiting", "reason": "name", "from": "/old/launcher", "to": "/new/launcher", "since": _ago(12)}
    [line] = update_lines.problems({"services": {"com.example.tool": entry}}, {}, NOW)
    assert line == ("service reload waiting for a person: com.example.tool (12 days, since 2026-11-04; macOS asks for "
                    "permissions in the name of /old/launcher, the declaration says /new/launcher; "
                    "run `platform reload com.example.tool` in front of the Mac)")


def test_the_job_that_runs_update_is_named_as_such_and_a_first_day_wait_says_today() -> None:
    entry = {"state": "waiting", "reason": "self", "since": _ago(0)}
    [line] = update_lines.problems({"services": {"com.example.update": entry}}, {}, NOW)
    assert "(today, since 2026-11-16; it is the job that runs update itself;" in line


def test_a_failed_install_is_named_apart_from_a_failed_reload() -> None:
    services = {"com.example.a": {"state": "failed", "action": "install", "attempts": 2, "error": "bootstrap: exited 5",
                                  "since": _ago(0)},
                "com.example.b": {"state": "failed", "action": "reload", "attempts": 1, "error": "start: died",
                                  "since": _ago(0)}}
    assert update_lines.problems({"services": services}, {}, NOW) == [
        "service install failed: com.example.a (2 attempts, today, since 2026-11-16: bootstrap: exited 5)",
        "service reload failed: com.example.b (1 attempts, today, since 2026-11-16: start: died)"]


def test_a_failed_reload_is_a_problem_and_a_held_one_is_only_a_note() -> None:
    services = {"com.example.a": {"state": "failed", "attempts": 3, "error": "bootstrap: exited 5", "since": _ago(1)},
                "com.example.b": {"state": "held", "since": _ago(2)},
                "com.example.c": {"state": "reloaded", "at": _ago(0)}}
    assert update_lines.problems({"services": services}, {}, NOW) == [
        "service reload failed: com.example.a (3 attempts, 1 days, since 2026-11-15: bootstrap: exited 5)"]
    assert update_lines.notes({"services": services}, {}, NOW) == ["service reload held: com.example.b (2 days, since 2026-11-14)"]


def test_a_fetch_is_named_only_once_it_has_failed_run_after_run_and_says_which_kind() -> None:
    repos = {"early": {"fetch_failures": 2, "fetch_kind": "connection", "fetch_failing_since": _ago(0)},
             "late": {"fetch_failures": 3, "fetch_kind": "authentication", "fetch_failing_since": _ago(1),
                      "error": "git fetch: exited 128: Permission denied (publickey)"}}
    assert update_lines.problems({"repos": repos}, {"late": "tools/late"}, NOW) == [
        "fetch failing: tools/late (authentication, 3 runs in a row, 1 days, since 2026-11-15: "
        "git fetch: exited 128: Permission denied (publickey))"]


def test_check_reads_the_record_the_update_left_and_counts_what_needs_someone(tmp_path: Path) -> None:
    platform = Platform(root=tmp_path, home=tmp_path)
    manifest = Manifest(folders=(), roles=(), envs="envs",
                        repos=(RepoEntry(name="tool", url="x", path="tools/tool", branch="develop"),))
    assert check._updates(manifest, platform) == [] and check.update_notes(manifest, platform) == []
    record.save(platform, {"repos": {"tool": {"fetch_failures": 3, "fetch_kind": "connection", "error": "timed out",
                                              "fetch_failing_since": _ago(0)}},
                           "services": {"com.example.b": {"state": "held", "since": _ago(0)}}})
    [problem] = check._updates(manifest, platform)
    assert problem.startswith("fetch failing: tools/tool (connection, 3 runs in a row")
    assert check.update_notes(manifest, platform)[0].startswith("service reload held: com.example.b")


def test_a_head_that_is_red_or_does_not_work_here_is_a_problem_and_a_wait_or_a_freeze_is_a_note() -> None:
    sha = "0123456789abcdef"
    repos = {"guard": {"held_back": {"why": "verify-failed", "commit": sha, "since": _ago(2),
                                     "detail": "verify failed: bash scripts/doctor.sh exited 1: findings"}},
             "red": {"held_back": {"why": "ci-red", "commit": sha, "since": _ago(0), "detail": "Actions failed: bats"}},
             "soon": {"held_back": {"why": "ci-pending", "commit": sha, "since": _ago(0), "detail": "Actions still running: bats"}},
             "stuck": {"held_back": {"why": "activate-failed", "commit": sha, "since": _ago(1), "detail": "bootstrap exited 1"}},
             "still": {"held_back": {"why": "frozen", "commit": None, "since": _ago(5), "detail": "waiting for the fix"}}}
    paths = {"guard": "tools/guard", "red": "tools/red", "soon": "tools/soon", "stuck": "tools/stuck", "still": "tools/still"}
    assert update_lines.problems({"repos": repos}, paths, NOW) == [
        "repo not updated: tools/guard (verify-failed, 0123456, 2 days, since 2026-11-14: "
        "verify failed: bash scripts/doctor.sh exited 1: findings)",
        "repo not updated: tools/red (ci-red, 0123456, today, since 2026-11-16: Actions failed: bats)",
        "repo not updated: tools/stuck (activate-failed, 0123456, 1 days, since 2026-11-15: bootstrap exited 1)"]
    assert update_lines.notes({"repos": repos}, paths, NOW) == [
        "repo waiting: tools/soon (ci-pending, 0123456, today, since 2026-11-16: Actions still running: bats)",
        "repo frozen: tools/still (waiting for the fix, 5 days, since 2026-11-11)"]


def test_a_fetch_streak_of_mixed_kinds_names_each_kind() -> None:
    repos = {"tool": {"fetch_failures": 3, "fetch_kind": "authentication", "fetch_failing_since": _ago(0),
                      "fetch_kinds": {"connection": 2, "authentication": 1}, "error": "x"}}
    [line] = update_lines.problems({"repos": repos}, {"tool": "tools/tool"}, NOW)
    assert line.startswith("fetch failing: tools/tool (connection x2, authentication x1, 3 runs in a row")


def test_an_auto_updated_repo_with_resident_services_and_no_restart_on_is_named() -> None:
    from agent_platform.core.manifest import ServiceEntry
    service = ServiceEntry(label="com.example.agent", tool="agent", working_directory="{root}", program=("true",),
                           logs="{root}/x", keep_alive=True)
    timer = ServiceEntry(label="com.example.timer", tool="timer", working_directory="{root}", program=("true",),
                         logs="{root}/x", keep_alive=False)
    repos = (RepoEntry(name="agent", url="u", path="tools/agent", branch="main", auto_update=True),
             RepoEntry(name="timer", url="u", path="tools/timer", branch="main", auto_update=True),
             RepoEntry(name="ok", url="u", path="tools/ok", branch="main", auto_update=True, restart_on=("src/",)))
    manifest = Manifest(folders=(), roles=(), envs="envs", repos=repos, links=(), commands=(),
                        services=(service, timer, dataclasses.replace(service, label="com.example.ok", tool="ok"),
                                  dataclasses.replace(service, label="com.example.own", tool="timer", restart_on=("x/",))))
    assert check._restart_on(manifest) == [
        "auto-updated repo restarts no service: tools/agent (it has resident services and no restart_on; "
        "declare the paths whose change restarts them)"]
