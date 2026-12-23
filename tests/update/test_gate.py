"""What `platform update` asks before it takes a new head: green Actions, commands that pass in a fresh checkout, an
activation that works; and a repository a machine stands still."""
import json
import os
import subprocess
import time

import pytest

from agent_platform.core.manifest import load
from agent_platform.core.platform import Platform
from agent_platform.update import update
from agent_platform.update._internal import ci_state, command_cost, gate
from conftest import git
from tool_checkout import Made, made  # noqa: F401  (the fixture)

GITHUB = "git@github.com:Synforger/tool.git"
GREEN = ("test", "completed", "success")
# Whether commands are run under `/usr/bin/time -l` on this machine.
TIMED = command_cost.timed(("x",)) != ("x",)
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


def _push_heads(made: Made, count: int) -> list[str]:
    """Push `count` commits one after another and return their hashes, oldest first (the last is the head)."""
    heads = []
    for number in range(count):
        made.push({"backend/app.py": f"a = {number + 2}\n"})
        heads.append(made.head(made.upstream))
    return heads


def _ci_on(made: Made, commit: str, *runs: tuple[str, str, str | None]) -> None:
    """Make GitHub answer with these check runs for this one commit."""
    (made.ci_answer.parent / f"ci-{commit}.json").write_text(json.dumps({"check_runs": [
        {"name": name, "status": status, "conclusion": conclusion} for name, status, conclusion in runs]}))


def test_a_head_still_running_moves_the_checkout_to_the_commit_before_it_when_that_is_green(made: Made) -> None:
    made.declare(require_ci=True, url=GITHUB)
    _, before_head, head = _push_heads(made, 3)
    _ci_on(made, head, RUNNING)
    _ci_on(made, before_head, GREEN)
    lines, failures = made.run()
    assert failures == 0 and made.head(made.checkout) == before_head
    assert lines[0] == (f"partial tools/tool: head {head[:7]} is still running, so moved to {before_head[:7]}, "
                        "the newest commit behind it with green Actions")
    assert lines[1].startswith(f"pulled  tools/tool ") and f"..{before_head[:7]} " in lines[1]
    held = made.held_back()
    assert held["why"] == "ci-pending" and held["commit"] == head and before_head[:7] in held["detail"]
    assert made.record()["applied"] == before_head
    assert made.run() == ([], 0) and made.head(made.checkout) == before_head
    _ci_on(made, head, GREEN)
    lines, failures = made.run()
    assert failures == 0 and lines[0].startswith("pulled") and made.head(made.checkout) == head
    assert made.held_back() is None


def test_a_red_commit_behind_a_running_head_is_passed_over_for_an_older_green_one(made: Made) -> None:
    made.declare(require_ci=True, url=GITHUB)
    green, red, head = _push_heads(made, 3)
    _ci_on(made, head, RUNNING)
    _ci_on(made, red, RED)
    _ci_on(made, green, GREEN)
    made.run()
    assert made.head(made.checkout) == green and made.held_back()["commit"] == head


def test_a_running_head_with_no_green_commit_within_the_look_back_is_held_as_before(made: Made, monkeypatch) -> None:
    monkeypatch.setattr(gate, "GREEN_ANCESTOR_LOOKBACK", 2)
    made.declare(require_ci=True, url=GITHUB)
    before = made.head(made.checkout)
    green, _, _, head = _push_heads(made, 4)
    _ci_on(made, head, RUNNING)
    _ci_on(made, green, GREEN)
    lines, failures = made.run()
    assert failures == 0 and made.head(made.checkout) == before
    assert len(lines) == 1 and lines[0].startswith(f"held    tools/tool: {head[:7]} not taken: ")
    assert made.held_back()["why"] == "ci-pending"
    assert f"/commits/{green}/check-runs" not in made.ci_log.read_text()


def test_a_red_head_is_not_looked_behind_for_a_green_commit(made: Made) -> None:
    made.declare(require_ci=True, url=GITHUB)
    before = made.head(made.checkout)
    green, head = _push_heads(made, 2)
    _ci_on(made, head, RED)
    _ci_on(made, green, GREEN)
    made.run()
    assert made.head(made.checkout) == before and made.held_back()["why"] == "ci-red"
    assert f"/commits/{green}/check-runs" not in made.ci_log.read_text()


def test_a_commit_taken_behind_a_running_head_is_checked_in_a_fresh_checkout_of_itself(made: Made, tmp_path) -> None:
    made.declare(require_ci=True, url=GITHUB, verify=(("sh", "-c", f'cat backend/app.py > "{tmp_path}/seen"'),))
    green, head = _push_heads(made, 2)
    _ci_on(made, head, RUNNING)
    _ci_on(made, green, GREEN)
    made.run()
    assert (tmp_path / "seen").read_text() == "a = 2\n" and made.head(made.checkout) == green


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
    made.ci_of_pull(176, merged, "a8f9815", GREEN, same_tree=False)
    made.run()
    assert made.held_back()["why"] == "ci-pending" and made.head(made.checkout) != merged
    made.ci(GREEN)
    _, failures = made.run()
    assert failures == 0 and made.head(made.checkout) == merged


PUSH_WORKFLOW = {".github/workflows/ci.yml": "name: CI\non: [push, pull_request]\njobs: {}\n"}


def _merged_on_push_repo(made: Made) -> str:
    """Merge a commit into a repository whose workflows run on a push, and let the checkout know it."""
    made.declare(require_ci=True, url=GITHUB)
    made.push({**PUSH_WORKFLOW, "backend/app.py": "a = 2\n"})
    git("fetch", "-q", cwd=made.checkout)
    return made.head(made.upstream)


def _ci_of(made: Made, commit: str) -> tuple[str, str]:
    return gate.ci_of(GITHUB, commit, made.checkout, gh=str(made.gh))


def test_a_merge_commit_with_no_run_yet_is_green_when_its_tree_is_that_of_the_green_pull_request(made: Made) -> None:
    merged = _merged_on_push_repo(made)
    made.ci_of_pull(176, merged, "a8f9815cafe", GREEN)
    assert _ci_of(made, merged) == (ci_state.GREEN, "the tree of PR #176, green on its head a8f9815")
    lines, failures = made.run()
    assert failures == 0 and lines[0].startswith("pulled") and made.head(made.checkout) == merged


def test_a_merge_commit_whose_tree_differs_from_the_pull_request_waits_for_its_own_run(made: Made) -> None:
    merged = _merged_on_push_repo(made)
    made.ci_of_pull(176, merged, "a8f9815cafe", GREEN, same_tree=False)
    assert _ci_of(made, merged)[0] == ci_state.PENDING
    made.ci_of_pull(176, merged, "a8f9815cafe", GREEN, same_tree=False, own=(RUNNING,))
    assert _ci_of(made, merged)[0] == ci_state.PENDING


@pytest.mark.parametrize("head_runs", [(RED,), (RUNNING,), (GREEN, ("lint", "in_progress", None)), ()])
def test_a_pull_request_that_is_not_green_does_not_make_its_merge_commit_green(made: Made, head_runs) -> None:
    merged = _merged_on_push_repo(made)
    made.ci_of_pull(176, merged, "a8f9815cafe", *head_runs)
    assert _ci_of(made, merged)[0] == ci_state.PENDING
    made.ci_of_pull(176, merged, "a8f9815cafe", *head_runs, own=(RUNNING,))
    assert _ci_of(made, merged)[0] == ci_state.PENDING


def test_a_merge_commit_whose_own_run_failed_is_red_even_when_the_pull_request_was_green(made: Made) -> None:
    merged = _merged_on_push_repo(made)
    made.ci_of_pull(176, merged, "a8f9815cafe", GREEN, own=(RED,))
    assert _ci_of(made, merged) == (ci_state.RED, "Actions failed: test")
    made.ci_of_pull(176, merged, "a8f9815cafe", GREEN, own=(GREEN, ("lint", "completed", "failure"), ("docs", "in_progress", None)))
    assert _ci_of(made, merged)[0] == ci_state.RED


def test_a_merge_commit_whose_own_run_is_still_running_is_green_on_the_same_tree_as_a_green_pull_request(made: Made) -> None:
    merged = _merged_on_push_repo(made)
    made.ci_of_pull(176, merged, "a8f9815cafe", GREEN, own=(RUNNING,))
    assert _ci_of(made, merged) == (ci_state.GREEN, "the tree of PR #176, green on its head a8f9815")


def test_a_merge_commit_is_not_green_on_a_tree_github_does_not_answer_for(made: Made) -> None:
    merged = _merged_on_push_repo(made)
    made.ci_of_pull(176, merged, "a8f9815cafe", GREEN, own=(RUNNING,))
    (made.ci_answer.parent / "tree-a8f9815cafe.json").unlink()
    assert _ci_of(made, merged)[0] == ci_state.PENDING


class FakeClock:
    """Stands in for gate's `time`: no second passes but the ones slept, and `on_sleep` is what GitHub does meanwhile."""

    def __init__(self, on_sleep=lambda slept: None) -> None:  # type: ignore[no-untyped-def]
        self.started = time.time()
        self.slept: list[float] = []
        self.on_sleep = on_sleep

    def time(self) -> float:
        return self.started + sum(self.slept)

    def monotonic(self) -> float:
        return sum(self.slept)

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.on_sleep(len(self.slept))


def _new_heads_are_asked_again(monkeypatch: pytest.MonkeyPatch, clock: FakeClock) -> None:
    """Put the age a new head is asked about again back to a minute, on the clock given."""
    monkeypatch.setattr(gate, "NEW_HEAD_AGE_S", 60.0)
    monkeypatch.setattr(gate, "time", clock)


@pytest.mark.parametrize("own", [(RUNNING,), ()])
@pytest.mark.parametrize("before", [[], "another merge commit"])
def test_a_merge_github_does_not_know_yet_is_asked_about_again_and_taken_in_the_same_run(
        made: Made, monkeypatch, own, before) -> None:
    merged = _merged_on_push_repo(made)
    made.ci_of_pull(176, merged, "a8f9815cafe", GREEN, own=own)
    pulls = made.ci_answer.parent / "pulls.json"
    caught_up = pulls.read_text()
    pulls.write_text(json.dumps(before) if before == [] else caught_up.replace(merged, "0" * 40))
    clock = FakeClock(lambda slept: pulls.write_text(caught_up) if slept == 3 else None)
    _new_heads_are_asked_again(monkeypatch, clock)
    lines, failures = made.run()
    assert failures == 0 and made.head(made.checkout) == merged and made.held_back() is None
    assert lines[0] == f"asked   tools/tool: about {merged[:7]} 4 times in 3s, waiting for GitHub to know the merge: success"
    assert lines[1].startswith("pulled  tools/tool ")


def test_a_merge_github_never_gets_to_know_is_held_once_the_head_is_a_minute_old_and_says_what_was_missing(
        made: Made, monkeypatch) -> None:
    merged = _merged_on_push_repo(made)
    made.ci(RUNNING)
    clock = FakeClock()
    _new_heads_are_asked_again(monkeypatch, clock)
    lines, failures = made.run()
    assert failures == 0 and made.head(made.checkout) != merged and made.held_back()["why"] == "ci-pending"
    assert 50 < sum(clock.slept) <= 60
    assert lines[-1] == (f"held    tools/tool: {merged[:7]} not taken: Actions still running: test "
                         "(GitHub names no pull request that made it; of this commit it lists none)")
    clock.slept.append(60.0)
    asked = len(clock.slept)
    assert made.run() == ([], 0) and len(clock.slept) == asked


@pytest.mark.parametrize("pull", [{"same_tree": False}, {"head_runs": (RUNNING,)}, {"own": (RED,)}])
def test_an_answer_github_is_sure_of_is_not_asked_for_again(made: Made, monkeypatch, pull: dict) -> None:
    merged = _merged_on_push_repo(made)
    fields = {"own": (RUNNING,), **pull}
    made.ci_of_pull(176, merged, "a8f9815cafe", *fields.pop("head_runs", (GREEN,)), **fields)
    clock = FakeClock()
    _new_heads_are_asked_again(monkeypatch, clock)
    made.run()
    assert made.head(made.checkout) != merged and clock.slept == []


PARENT_AT = "2026-12-20T18:51:56Z"
AFTER_PARENT = "2026-12-20T18:52:01Z"
BEFORE_PARENT = "2026-12-20T18:51:30Z"
AFTER_PARENT_REASON = "PR #176 green on its head a8f9815, run after develop's last move"  # + the parent's 7 letters


def test_a_merge_commit_whose_tree_differs_is_green_when_the_suites_were_created_after_the_commit_it_was_made_on(made: Made) -> None:
    merged = _merged_on_push_repo(made)
    made.ci_of_pull(176, merged, "a8f9815cafe", GREEN, same_tree=False, own=(RUNNING,), parent_at=PARENT_AT, suite_at=AFTER_PARENT)
    assert _ci_of(made, merged) == (ci_state.GREEN, f"{AFTER_PARENT_REASON} {merged[:7]}")
    lines, failures = made.run()
    assert failures == 0 and lines[0].startswith("pulled") and made.head(made.checkout) == merged


def test_a_skipped_run_of_an_early_suite_does_not_hold_back_a_merge_commit_the_other_suites_were_created_after(made: Made) -> None:
    merged = _merged_on_push_repo(made)
    made.ci_of_pull(176, merged, "a8f9815cafe", GREEN, ("gates", "completed", "skipped", BEFORE_PARENT), same_tree=False,
                    own=(RUNNING,), parent_at=PARENT_AT, suite_at=AFTER_PARENT)
    assert _ci_of(made, merged)[0] == ci_state.GREEN


def test_a_merge_commit_waits_when_the_earliest_suite_was_created_before_the_commit_it_was_made_on(made: Made) -> None:
    merged = _merged_on_push_repo(made)
    made.ci_of_pull(176, merged, "a8f9815cafe", GREEN, ("lint", "completed", "success", BEFORE_PARENT), same_tree=False,
                    own=(RUNNING,), parent_at=PARENT_AT, suite_at=AFTER_PARENT)
    assert _ci_of(made, merged)[0] == ci_state.PENDING


def test_a_run_started_again_after_develop_moved_waits_since_its_suite_keeps_the_time_of_the_first_event(made: Made) -> None:
    # The re-run began after the parent, but it runs on the merge made by the first event, on the older develop.
    merged = _merged_on_push_repo(made)
    made.ci_of_pull(176, merged, "a8f9815cafe", GREEN, same_tree=False, own=(RUNNING,), parent_at=PARENT_AT,
                    suite_at=BEFORE_PARENT, started=AFTER_PARENT)
    assert _ci_of(made, merged)[0] == ci_state.PENDING


@pytest.mark.parametrize("what", ["parent unanswered", "parent without a time", "run without a suite", "suite unanswered",
                                  "suite without a time", "no parent"])
def test_a_merge_commit_waits_when_a_time_it_would_be_judged_by_is_missing(made: Made, what: str) -> None:
    merged = _merged_on_push_repo(made)
    made.ci_of_pull(176, merged, "a8f9815cafe", GREEN, same_tree=False, own=(RUNNING,),
                    parent_at=None if what == "no parent" else PARENT_AT,
                    suite_at=None if what == "run without a suite" else AFTER_PARENT)
    parent_file = made.ci_answer.parent / f"tree-{merged}-parent.json"
    suite_file = made.ci_answer.parent / "suite-100.json"
    if what == "parent unanswered":
        parent_file.unlink()
    if what == "parent without a time":
        parent_file.write_text(json.dumps({"committer": {"date": "yesterday"}}))
    if what == "suite unanswered":
        suite_file.unlink()
    if what == "suite without a time":
        suite_file.write_text(json.dumps({"id": 100}))
    assert _ci_of(made, merged)[0] == ci_state.PENDING


@pytest.mark.parametrize("head_runs", [(RED,), (RUNNING,), (GREEN, ("lint", "completed", "failure"))])
def test_a_suite_after_the_parent_does_not_make_a_merge_commit_green_when_a_check_is_not_green(made: Made, head_runs) -> None:
    merged = _merged_on_push_repo(made)
    made.ci_of_pull(176, merged, "a8f9815cafe", *head_runs, same_tree=False, own=(RUNNING,), parent_at=PARENT_AT,
                    suite_at=AFTER_PARENT)
    assert _ci_of(made, merged)[0] == ci_state.PENDING


def test_a_merge_commit_whose_own_run_failed_stays_red_though_the_pull_requests_suites_were_created_after_the_parent(made: Made) -> None:
    merged = _merged_on_push_repo(made)
    made.ci_of_pull(176, merged, "a8f9815cafe", GREEN, same_tree=False, own=(RED,), parent_at=PARENT_AT, suite_at=AFTER_PARENT)
    assert _ci_of(made, merged) == (ci_state.RED, "Actions failed: test")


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


def test_the_long_commands_of_a_full_check_are_read_beside_verify_and_the_product_keeps_the_install_tests_there() -> None:
    from pathlib import Path
    product = load(Path(__file__).resolve().parents[2])
    guard = next(repo for repo in product.repos if repo.name == "guard-dispatcher")
    assert [command[1] for command in guard.verify] == ["scripts/doctor.sh", "scripts/self-test.sh"]
    assert guard.verify_full == (("python3", ".tooling/runners/run_bats.py", "--limit", "120", "tests/scripts/install.bats"),)


def test_the_memory_guard_is_a_service_the_manifest_restarts_when_its_code_changes() -> None:
    from pathlib import Path
    product = load(Path(__file__).resolve().parents[2])
    service = next(each for each in product.services if each.label == "com.synforger.memguard")
    repo = next(each for each in product.repos if each.name == service.tool)
    assert service.keep_alive and service.program[-1] == "memguard"
    assert "src/agent_platform/memguard/" in repo.restart_on


def test_the_activation_runs_after_the_environment_and_the_build_and_before_the_restart(made: Made) -> None:
    from agent_platform.update._internal import steps
    made.declare(activate=("true",), restart_on=("backend/",))
    assert steps.steps_after(made.manifest.repos[0], ["backend/app.py"], services=list(made.manifest.services[:1])) == [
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


def test_a_verify_folder_a_killed_run_left_registered_is_cleared_and_the_head_is_checked(made: Made) -> None:
    commit = made.head(made.checkout)
    leftover = made.platform.root / gate.VERIFY_DIR / f"tool-{commit[:12]}"
    leftover.parent.mkdir(parents=True)
    git("worktree", "add", "--detach", "-q", str(leftover), commit, cwd=made.checkout)
    assert leftover.is_dir()
    assert gate.verify(made.checkout, "tool", commit, (("true",),), made.platform) is None
    assert not leftover.exists()
    assert made.checkout.joinpath(".git/worktrees").exists() is False or not list(made.checkout.joinpath(".git/worktrees").iterdir())


def test_a_registration_whose_folder_is_gone_does_not_stop_the_check(made: Made) -> None:
    commit = made.head(made.checkout)
    gone = made.platform.root / gate.VERIFY_DIR / f"tool-{commit[:12]}"
    gone.parent.mkdir(parents=True)
    git("worktree", "add", "--detach", "-q", str(gone), commit, cwd=made.checkout)
    subprocess.run(["rm", "-rf", str(gone)], check=True)
    assert gate.verify(made.checkout, "tool", commit, (("true",),), made.platform) is None


@pytest.mark.skipif(not TIMED, reason="/usr/bin/time -l is read on macOS")
def test_the_cost_of_each_command_is_taken_from_the_time_report_and_kept_out_of_the_failure_text(made: Made) -> None:
    commit = made.head(made.checkout)
    costs: list[command_cost.CommandCost] = []
    failure = gate.verify(made.checkout, "tool", commit, (("sh", "-c", "echo oops >&2; exit 3"),), made.platform, costs=costs)
    assert len(costs) == 1 and "oops" in failure and "maximum resident set size" not in failure
    assert gate.verify(made.checkout, "tool", commit, (("true",), ("sh", "-c", "sleep 0.2")), made.platform, costs=costs) is None
    assert len(costs) == 3 and all(each.max_rss_mb > 0 for each in costs)


def test_a_command_that_hangs_is_killed_with_what_it_started(made: Made, tmp_path) -> None:
    marker = tmp_path / "child-pid"
    failure = gate.run(("sh", "-c", f'sleep 30 & echo $! > "{marker}"; wait'), made.checkout, made.platform, timeout_s=1)
    assert "still running after 1 s" in failure
    child = int(marker.read_text())
    deadline = time.monotonic() + 5
    while _alive(child) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(child)


def _alive(pid: int) -> bool:
    """Whether a process with this id exists."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True
