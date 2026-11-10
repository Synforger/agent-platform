"""Which steps a moved checkout needs: the pure decision of `platform update`."""
from agent_platform.core.manifest import RepoEntry
from agent_platform.update._internal import steps

CLIENT = RepoEntry(name="client", url="", path="tools/client", branch="develop", env=True,
                   prepare=("task", "build"), restart_on=("backend/", "pyproject.toml", "uv.lock"))


def test_no_change_asks_for_nothing() -> None:
    assert steps.steps_after(CLIENT, [], has_services=True) == []


def test_a_screen_change_is_built_but_restarts_nothing() -> None:
    assert steps.steps_after(CLIENT, ["frontend/src/App.jsx"], has_services=True) == [steps.PREPARE]


def test_a_backend_change_is_built_and_restarted() -> None:
    assert steps.steps_after(CLIENT, ["backend/main.py"], has_services=True) == [steps.PREPARE, steps.RESTART]


def test_a_dependency_change_syncs_the_environment_first() -> None:
    assert steps.steps_after(CLIENT, ["uv.lock"], has_services=True) == [steps.SYNC_ENV, steps.PREPARE, steps.RESTART]


def test_a_dependency_change_of_a_tool_without_an_environment_syncs_nothing() -> None:
    plain = RepoEntry(name="plain", url="", path="tools/plain", branch="main")
    assert steps.steps_after(plain, ["pyproject.toml"], has_services=False) == []


def test_a_restart_needs_a_resident_service() -> None:
    assert steps.steps_after(CLIENT, ["backend/main.py"], has_services=False) == [steps.PREPARE]


def test_a_folder_matches_with_or_without_its_slash_and_not_by_a_longer_name() -> None:
    bare = RepoEntry(name="t", url="", path="t", branch="main", restart_on=("backend",))
    assert steps.steps_after(bare, ["backend/a.py"], has_services=True) == [steps.RESTART]
    assert steps.steps_after(bare, ["backend-tools/a.py"], has_services=True) == []
    assert steps.steps_after(CLIENT, ["pyproject.toml.bak"], has_services=True) == [steps.PREPARE]


def test_owed_and_new_steps_merge_once_each_in_running_order() -> None:
    assert steps.merged([steps.RESTART], [steps.PREPARE, steps.RESTART]) == [steps.PREPARE, steps.RESTART]
    assert steps.merged([steps.PREPARE], []) == [steps.PREPARE]


def test_a_change_only_under_restart_ignore_is_built_but_restarts_nothing() -> None:
    client = RepoEntry(name="client", url="", path="tools/client", branch="develop", env=True,
                       prepare=("task", "build"), restart_on=("backend/",), restart_ignore=("backend/tests/",))
    assert steps.steps_after(client, ["backend/tests/test_main.py"], has_services=True) == [steps.PREPARE]
    assert steps.steps_after(client, ["backend/tests/test_main.py", "backend/main.py"],
                             has_services=True) == [steps.PREPARE, steps.RESTART]
