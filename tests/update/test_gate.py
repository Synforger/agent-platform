"""What `platform update` asks before it takes a new head: green Actions, commands that pass in a fresh checkout, an
activation that works; and a repository a machine stands still."""
import subprocess

import pytest

from agent_platform.core.manifest import load
from agent_platform.core.platform import Platform
from agent_platform.update import update
from agent_platform.update._internal import ci_state, gate
from conftest import git
from tool_checkout import Made, made  # noqa: F401  (the fixture)

GITHUB = "git@github.com:Synforger/tool.git"
GREEN = ("test", "completed", "success")
RED = ("test", "completed", "failure")
RUNNING = ("test", "in_progress", None)


def test_a_hand_pull_is_restarted_even_while_the_next_head_is_held_back(made: Made) -> None:
    made.declare(require_ci=True, url=GITHUB)
    assert made.run() == ([], 0)
    made.push({"backend/app.py": "a = 2\n"})
    git("pull", "-q", "--ff-only", cwd=made.checkout)
    pulled = made.head(made.checkout)
    made.push({"backend/app.py": "a = 3\n"})
    made.ci(RED)
    lines, failures = made.run()
    assert failures == 0 and lines[0].startswith("caught  tools/tool") and lines[1].startswith("held    tools/tool: ")
    assert made.head(made.checkout) == pulled and len(made.restarts()) == 1
    assert made.record()["applied"] == pulled


def test_a_head_is_taken_only_once_its_actions_are_green(made: Made) -> None:
    made.declare(require_ci=True, url=GITHUB)
    made.push({"backend/app.py": "a = 2\n"})
    before = made.head(made.checkout)
    made.ci(RED)
    lines, failures = made.run()
    assert failures == 0 and len(lines) == 1 and lines[0].startswith("held    tools/tool: ") and "Actions failed: test" in lines[0]
    assert made.head(made.checkout) == before and made.held_back()["why"] == "ci-red"
    assert made.run() == ([], 0)
    assert made.held_back()["since"]
    made.ci(GREEN)
    lines, failures = made.run()
    assert failures == 0 and lines[0].startswith("pulled")
    assert made.head(made.checkout) == made.head(made.upstream) and made.held_back() is None
    assert f"api repos/Synforger/tool/commits/{made.head(made.upstream)}/check-runs" in made.ci_log.read_text()


@pytest.mark.parametrize("answer, why", [(RUNNING, "ci-pending"), (None, "ci-unknown")])
def test_a_head_whose_actions_are_not_done_or_not_known_is_not_taken(made: Made, answer, why: str) -> None:
    made.declare(require_ci=True, url=GITHUB)
    made.push({"backend/app.py": "a = 2\n"})
    if answer:
        made.ci(answer)
    before = made.head(made.checkout)
    made.run()
    assert made.head(made.checkout) == before and made.held_back()["why"] == why


def test_a_merge_commit_without_runs_of_its_own_is_judged_by_the_pull_request_that_made_it(made: Made) -> None:
    # The guard's Actions run on pull requests only: the commit a merge makes on develop has no run.
    made.declare(require_ci=True, url=GITHUB)
    made.push({"backend/app.py": "a = 2\n"})
    merged = made.head(made.upstream)
    made.ci_of_pull(176, merged, "a8f9815", RED)
    lines, _ = made.run()
    assert made.held_back()["why"] == "ci-red" and "on PR #176" in lines[0]
    made.ci_of_pull(176, merged, "a8f9815", GREEN)
    lines, failures = made.run()
    assert failures == 0 and lines[0].startswith("pulled") and made.head(made.checkout) == merged


@pytest.mark.parametrize("trigger", ["  push:\n    branches: [develop]\n", "  - push\n  - pull_request\n", None])
def test_a_merge_commit_whose_workflows_run_on_a_push_waits_for_its_own_run(made: Made, trigger: str | None) -> None:
    # A pull request's run may test only what it touched; the push run after the merge tests everything.
    workflow = "name: CI\non: [push, pull_request]\njobs: {}\n" if trigger is None else f"name: CI\non:\n{trigger}jobs: {{}}\n"
    made.declare(require_ci=True, url=GITHUB)
    made.push({".github/workflows/ci.yml": workflow, "backend/app.py": "a = 2\n"})
    merged = made.head(made.upstream)
    made.ci_of_pull(176, merged, "a8f9815", GREEN)
    made.run()
    assert made.held_back()["why"] == "ci-pending" and made.head(made.checkout) != merged
    made.ci(GREEN)
    _, failures = made.run()
    assert failures == 0 and made.head(made.checkout) == merged


def test_a_workflow_whose_push_is_not_an_event_does_not_wait() -> None:
    from agent_platform.update._internal.gate import _triggers_on_push
    assert not _triggers_on_push("on:\n  pull_request:\njobs:\n  a:\n    steps:\n      - with:\n          push: true\n")
    assert not _triggers_on_push("on: pull_request  # not push\n")
    assert _triggers_on_push("'on':\n  workflow_dispatch:\n  push:\n")


def test_a_commit_with_no_runs_and_no_pull_request_is_not_known(made: Made) -> None:
    made.declare(require_ci=True, url=GITHUB)
    made.push({"backend/app.py": "a = 2\n"})
    made.ci()
    made.run()
    assert made.held_back()["why"] == "ci-unknown"


def test_a_check_that_hangs_is_stopped_and_counts_as_failed(made: Made, monkeypatch) -> None:
    monkeypatch.setattr(gate, "VERIFY_TIMEOUT_S", 1)
    made.declare(verify=(("sleep", "5"),))
    made.push({"backend/app.py": "a = 2\n"})
    before = made.head(made.checkout)
    made.run()
    assert made.head(made.checkout) == before and made.held_back()["why"] == "verify-failed"
    assert "still running after 1 s" in made.held_back()["detail"]


def test_no_question_is_asked_of_github_while_there_is_nothing_new(made: Made) -> None:
    made.declare(require_ci=True, url=GITHUB)
    assert made.run() == ([], 0)
    assert not made.ci_log.exists()


def test_a_head_is_checked_in_a_fresh_checkout_of_itself_before_it_is_taken(made: Made, tmp_path) -> None:
    ran = tmp_path / "ran"
    made.declare(verify=(("sh", "-c", f'echo run >> "{ran}"; test "$(cat backend/app.py)" = "a = 2"'),))
    made.push({"backend/app.py": "a = 2\n"})
    lines, failures = made.run()
    assert failures == 0 and lines[0].startswith("pulled") and ran.read_text() == "run\n"
    assert subprocess.run(["git", "worktree", "list"], cwd=made.checkout, capture_output=True,
                          text=True).stdout.count("\n") == 1
    assert not list((made.platform.root / "cache/platform/verify").iterdir())


def test_a_head_that_fails_its_checks_is_left_and_not_checked_again_until_the_head_moves(made: Made, tmp_path) -> None:
    ran = tmp_path / "ran"
    made.declare(verify=(("sh", "-c", f'echo run >> "{ran}"; test "$(cat backend/app.py)" = "a = 3"'),))
    made.push({"backend/app.py": "a = 2\n"})
    before = made.head(made.checkout)
    lines, failures = made.run()
    assert failures == 0 and "verify failed: sh -c" in lines[0] and made.head(made.checkout) == before
    held = made.held_back()
    assert held["why"] == "verify-failed" and held["commit"] == made.head(made.upstream)
    assert made.run() == ([], 0) and ran.read_text() == "run\n"
    assert made.held_back()["since"] == held["since"]
    made.push({"backend/app.py": "a = 3\n"})
    assert made.run()[0][0].startswith("pulled") and ran.read_text() == "run\nrun\n" and made.held_back() is None


def test_an_activation_that_works_runs_after_the_move(made: Made, tmp_path) -> None:
    activated = tmp_path / "activated"
    made.declare(activate=("sh", "-c", f'cat backend/app.py >> "{activated}"'))
    made.push({"backend/app.py": "a = 2\n"})
    lines, failures = made.run()
    assert failures == 0 and "activate tools/tool (sh -c cat backend/app.py >> " in "\n".join(lines)
    assert activated.read_text() == "a = 2\n"
    assert [line.split()[0] for line in lines] == ["pulled", "prepare", "activate", "restart"]
    assert made.record()["owed"] == []


def test_an_activation_that_fails_puts_the_checkout_back_and_the_commit_is_not_tried_again(made: Made) -> None:
    made.declare(activate=("sh", "-c", "! grep -q bad backend/app.py"))
    before = made.head(made.checkout)
    made.push({"backend/app.py": "bad\n"})
    lines, failures = made.run()
    assert failures == 1 and f"back at {before[:7]}" in lines[0] and "activate failed on" in lines[0]
    assert made.head(made.checkout) == before and (made.checkout / "backend/app.py").read_text() == "a = 1\n"
    assert made.record()["owed"] == []
    held = made.held_back()
    assert held["why"] == "activate-failed" and held["commit"] == made.head(made.upstream)
    assert made.run() == ([], 0) and made.head(made.checkout) == before
    made.push({"backend/app.py": "a = 5\n"})
    assert any(line.startswith("activate tools/tool") for line in made.run()[0]) and made.held_back() is None


def test_a_checkout_someone_moved_to_the_failed_commit_is_activated_again_and_cleared_when_it_works(
        made: Made, tmp_path) -> None:
    unwell = tmp_path / "unwell"
    made.declare(activate=("sh", "-c", f'test ! -e "{unwell}"'))
    unwell.touch()
    made.push({"backend/app.py": "a = 6\n"})
    assert made.run()[1] == 1
    git("merge", "-q", "--ff-only", "origin/develop", cwd=made.checkout)
    lines, failures = made.run()
    assert failures == 1 and "activate failed on" in lines[0] and made.held_back()["why"] == "activate-failed"
    unwell.unlink()
    lines, failures = made.run()
    # The hand move brought a backend change nobody restarted, so the restart owed for it follows the activation.
    assert failures == 0 and lines == [f'activate tools/tool (sh -c test ! -e "{unwell}")', "restart com.example.tool"]
    assert made.held_back() is None


def test_a_frozen_repository_is_not_fetched_nor_moved_and_says_why_once(made: Made) -> None:
    made.declare(freeze="waiting for the fix of #123")
    git("remote", "set-url", "origin", str(made.checkout.parent / "nowhere.git"), cwd=made.checkout)
    lines, failures = made.run()
    assert (lines, failures) == (["frozen  tools/tool: waiting for the fix of #123"], 0)
    since = made.held_back()["since"]
    assert made.run() == ([], 0) and made.held_back()["since"] == since and made.held_back()["why"] == "frozen"
    made.declare(freeze=None)
    git("remote", "set-url", "origin", made.url, cwd=made.checkout)
    assert made.run() == ([], 0) and made.held_back() is None


def test_a_freeze_without_a_reason_is_refused_when_the_manifest_is_read(tmp_path) -> None:
    (tmp_path / "layout.toml").write_text('folders = []\nroles = []\nenvs = "envs"\n')
    (tmp_path / "repos.toml").write_text('[[repo]]\nname = "x"\nurl = "u"\npath = "p"\nbranch = "b"\nfreeze = " "\n')
    with pytest.raises(ValueError, match="freeze needs a reason"):
        load(tmp_path)


def test_the_new_repository_fields_are_read_as_tuples(tmp_path) -> None:
    (tmp_path / "layout.toml").write_text('folders = []\nroles = []\nenvs = "envs"\n')
    (tmp_path / "repos.toml").write_text(
        '[[repo]]\nname = "x"\nurl = "u"\npath = "p"\nbranch = "b"\nrequire_ci = true\n'
        'verify = [["bats", "t.bats"], ["bash", "doctor.sh"]]\nactivate = ["bash", "boot.sh"]\nfreeze = "why"\n')
    [repo] = load(tmp_path).repos
    assert (repo.require_ci, repo.verify, repo.activate, repo.freeze) == (
        True, (("bats", "t.bats"), ("bash", "doctor.sh")), ("bash", "boot.sh"), "why")


def test_the_activation_runs_after_the_environment_and_the_build_and_before_the_restart(made: Made) -> None:
    from agent_platform.update._internal import steps
    made.declare(activate=("true",), restart_on=("backend/",))
    assert steps.steps_after(made.manifest.repos[0], ["backend/app.py"], has_services=True) == [
        "prepare", "activate", "restart"]
    assert steps.merged(["restart"], ["activate"]) == ["activate", "restart"]


def test_a_step_nobody_knows_is_a_failure_and_not_a_silent_success(made: Made) -> None:
    with pytest.raises(update.UpdateError, match="unknown step"):
        update._run_step(made.manifest, made.platform, made.manifest.repos[0], "dance", [], launchctl="x", uv="uv")


def test_check_runs_are_read_as_one_answer() -> None:
    summarize = ci_state.summarize
    assert summarize({"check_runs": []})[0] == ci_state.UNKNOWN
    assert summarize({"check_runs": [{"status": "completed", "conclusion": "success"},
                                     {"status": "completed", "conclusion": "skipped"}]})[0] == ci_state.GREEN
    assert summarize({"check_runs": [{"status": "completed", "conclusion": "success"},
                                     {"status": "in_progress"}]})[0] == ci_state.PENDING
    assert summarize({"check_runs": [{"name": "bats", "status": "completed", "conclusion": "failure"},
                                     {"status": "in_progress"}]}) == (ci_state.RED, "Actions failed: bats")
    assert summarize({"check_runs": [{"name": "x", "status": "completed", "conclusion": "cancelled"}]})[0] == ci_state.RED


def test_only_the_newest_run_of_each_name_decides() -> None:
    summarize = ci_state.summarize
    cancelled = {"id": 1, "name": "gates", "status": "completed", "conclusion": "cancelled"}
    passed = {"id": 3, "name": "gates", "status": "completed", "conclusion": "success"}
    assert summarize({"check_runs": [cancelled, passed]}) == (ci_state.GREEN, "Actions green (1 runs)")
    assert summarize({"check_runs": [passed, cancelled]})[0] == ci_state.GREEN
    failed_later = {"id": 5, "name": "gates", "status": "completed", "conclusion": "failure"}
    assert summarize({"check_runs": [passed, failed_later]}) == (ci_state.RED, "Actions failed: gates")
    running_later = {"id": 4, "name": "gates", "status": "in_progress"}
    assert summarize({"check_runs": [cancelled, running_later]})[0] == ci_state.PENDING
    other_failed = {"id": 2, "name": "choices", "status": "completed", "conclusion": "failure"}
    assert summarize({"check_runs": [cancelled, other_failed, passed]}) == (ci_state.RED, "Actions failed: choices")


@pytest.mark.parametrize("url, name", [("git@github.com:Synforger/guard-dispatcher.git", "Synforger/guard-dispatcher"),
                                       ("https://github.com/Synforger/manifest", "Synforger/manifest"),
                                       ("file:///tmp/x.git", None)])
def test_the_repository_is_named_from_its_clone_url(url: str, name: str | None) -> None:
    assert ci_state.slug(url) == name


def test_a_failed_check_names_the_test_that_failed_though_stderr_has_words_of_its_own(tmp_path) -> None:
    passed = "".join(f"echo 'ok {number} a test that passes'; " for number in range(2, 60))
    script = f"echo 'not ok 1 installs the hook'; {passed}echo 'kill: (21875) - No such process' >&2; exit 1"
    platform = Platform(root=tmp_path, home=tmp_path)
    # In a file, so that what is looked for is not in the command's own words, which the answer repeats.
    (tmp_path / "check.sh").write_text(script)
    said = gate.run(("sh", "check.sh"), tmp_path, platform, timeout_s=60)
    assert "not ok 1 installs the hook" in said
    assert "No such process" in said
    log = (tmp_path / gate.FAILURE_LOG).read_text()
    assert "ok 59 a test that passes" in log and "No such process" in log


def test_a_check_that_fails_without_naming_a_test_shows_the_end_of_both_streams(tmp_path) -> None:
    platform = Platform(root=tmp_path, home=tmp_path)
    (tmp_path / "check.sh").write_text("echo the last word; echo a warning >&2; exit 3")
    said = gate.run(("sh", "check.sh"), tmp_path, platform, timeout_s=60)
    assert "exited 3" in said and "the last word" in said and "a warning" in said
