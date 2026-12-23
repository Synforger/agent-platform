"""Which steps a moved checkout needs: the pure decision of `platform update`."""
from agent_platform.core.manifest import RepoEntry, ServiceEntry
from agent_platform.update._internal import steps

CLIENT = RepoEntry(name="client", url="", path="tools/client", branch="develop", env=True,
                   prepare=("task", "build"), restart_on=("backend/", "pyproject.toml", "uv.lock"))
BACKEND = ServiceEntry(label="com.example.backend", tool="client", working_directory="", program=("true",), logs="",
                       keep_alive=True)
ENGINE = ServiceEntry(label="com.example.engine", tool="client", working_directory="", program=("true",), logs="",
                      keep_alive=True, restart_on=("engines/speech/",))
ENGINE_STEP = "service:com.example.engine"


def test_no_change_asks_for_nothing() -> None:
    assert steps.steps_after(CLIENT, [], services=[BACKEND]) == []


def test_a_screen_change_is_built_but_restarts_nothing() -> None:
    assert steps.steps_after(CLIENT, ["frontend/src/App.jsx"], services=[BACKEND]) == [steps.PREPARE]


def test_a_backend_change_is_built_and_restarted() -> None:
    assert steps.steps_after(CLIENT, ["backend/main.py"], services=[BACKEND]) == [steps.PREPARE, steps.RESTART]


def test_a_dependency_change_syncs_the_environment_first() -> None:
    assert steps.steps_after(CLIENT, ["uv.lock"], services=[BACKEND]) == [steps.SYNC_ENV, steps.PREPARE, steps.RESTART]


def test_a_dependency_change_of_a_tool_without_an_environment_syncs_nothing() -> None:
    plain = RepoEntry(name="plain", url="", path="tools/plain", branch="main")
    assert steps.steps_after(plain, ["pyproject.toml"], services=[]) == []


def test_a_restart_needs_a_resident_service() -> None:
    assert steps.steps_after(CLIENT, ["backend/main.py"], services=[]) == [steps.PREPARE]


def test_a_folder_matches_with_or_without_its_slash_and_not_by_a_longer_name() -> None:
    bare = RepoEntry(name="t", url="", path="t", branch="main", restart_on=("backend",))
    assert steps.steps_after(bare, ["backend/a.py"], services=[BACKEND]) == [steps.RESTART]
    assert steps.steps_after(bare, ["backend-tools/a.py"], services=[BACKEND]) == []
    assert steps.steps_after(CLIENT, ["pyproject.toml.bak"], services=[BACKEND]) == [steps.PREPARE]


def test_owed_and_new_steps_merge_once_each_in_running_order() -> None:
    assert steps.merged([steps.RESTART], [steps.PREPARE, steps.RESTART]) == [steps.PREPARE, steps.RESTART]
    assert steps.merged([steps.PREPARE], []) == [steps.PREPARE]


def test_a_change_only_under_restart_ignore_is_built_but_restarts_nothing() -> None:
    client = RepoEntry(name="client", url="", path="tools/client", branch="develop", env=True,
                       prepare=("task", "build"), restart_on=("backend/",), restart_ignore=("backend/tests/",))
    assert steps.steps_after(client, ["backend/tests/test_main.py"], services=[BACKEND]) == [steps.PREPARE]
    assert steps.steps_after(client, ["backend/tests/test_main.py", "backend/main.py"],
                             services=[BACKEND]) == [steps.PREPARE, steps.RESTART]


def test_a_service_with_its_own_paths_is_restarted_by_them_and_not_by_the_tools() -> None:
    both = [BACKEND, ENGINE]
    assert steps.steps_after(CLIENT, ["backend/main.py"], services=both) == [steps.PREPARE, steps.RESTART]
    assert steps.steps_after(CLIENT, ["engines/speech/main.swift"], services=both) == [steps.PREPARE, ENGINE_STEP]
    assert steps.steps_after(CLIENT, ["backend/main.py"], services=[ENGINE]) == [steps.PREPARE]


def test_a_step_names_the_services_it_takes_down() -> None:
    both = [BACKEND, ENGINE]
    assert steps.restarted_by(steps.RESTART, both) == [BACKEND]
    assert steps.restarted_by(ENGINE_STEP, both) == [ENGINE]
    assert steps.restarted_by(steps.PREPARE, both) == steps.restarted_by(ENGINE_STEP, [BACKEND]) == []


def test_a_services_own_step_is_kept_once_and_runs_after_the_tools_restart() -> None:
    assert steps.merged([ENGINE_STEP], [steps.RESTART, ENGINE_STEP]) == [steps.RESTART, ENGINE_STEP]
