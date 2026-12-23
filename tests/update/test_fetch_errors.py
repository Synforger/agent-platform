"""What a failed `git fetch` says, sorted into a dropped connection, a refused login and anything else."""
import pytest

from agent_platform.update._internal import fetch_errors

CLOSED = """kex_exchange_identification: Connection closed by remote host
Connection closed by 140.82.112.4 port 22
fatal: Could not read from remote repository.

Please make sure you have the correct access rights
and the repository exists."""
TIMED_OUT = """ssh: connect to host github.com port 22: Operation timed out
fatal: Could not read from remote repository.

Please make sure you have the correct access rights
and the repository exists."""
REFUSED = """git@github.com: Permission denied (publickey).
fatal: Could not read from remote repository.

Please make sure you have the correct access rights
and the repository exists."""


@pytest.mark.parametrize("stderr, kind", [
    (CLOSED, fetch_errors.CONNECTION),
    (TIMED_OUT, fetch_errors.CONNECTION),
    ("ssh: Could not resolve hostname github.com: nodename nor servname provided", fetch_errors.CONNECTION),
    ("fatal: unable to access 'https://x/': Could not resolve host: github.com", fetch_errors.CONNECTION),
    (REFUSED, fetch_errors.AUTHENTICATION),
    ("remote: Invalid username or password.\nfatal: Authentication failed for 'https://x/'", fetch_errors.AUTHENTICATION),
    ("error: cannot lock ref 'refs/remotes/origin/develop': is at abc but expected def", fetch_errors.REF_RACE),
    ("fatal: '/x/nowhere.git' does not appear to be a git repository", fetch_errors.OTHER),
    ("fatal: Could not read from remote repository.\n\nPlease make sure you have the correct access rights", fetch_errors.OTHER),
])
def test_a_failed_fetch_is_sorted_by_what_git_and_ssh_said(stderr: str, kind: str) -> None:
    assert fetch_errors.classify(stderr) == kind


def test_a_dropped_connection_is_not_taken_for_a_refused_login_though_both_end_with_the_same_advice() -> None:
    assert fetch_errors.classify(CLOSED) != fetch_errors.classify(REFUSED)
