"""`platform update`'s fetch: the ssh options that make a quiet connection fail early, and the one try more after a
connection failure."""
import re
import socket
import subprocess
import time
from pathlib import Path

import pytest

from agent_platform.update import update
from agent_platform.update._internal import fetch_errors
from conftest import git
from tool_checkout import Made, made  # noqa: F401  (the fixture)

CONNECTION_STDERR = "ssh: connect to host github.com port 22: Operation timed out\nfatal: Could not read from remote repository.\n"
LOGIN_STDERR = "git@github.com: Permission denied (publickey).\nfatal: Could not read from remote repository.\n"

REF_RACE_STDERR = ("error: cannot lock ref 'refs/remotes/origin/develop': is at 95557c94b43c but expected 3b9d8d2ac60a\n"
                   " ! 3b9d8d2..95557c9  develop -> origin/develop  (unable to update local ref)\n")

real_run = subprocess.run


class FakeFetch:
    """Stands in for `subprocess.run` of `git fetch`: answers each fetch from `answers` (stderr, or None to run the
    real one), and notes the environment each was given."""

    def __init__(self, answers: list[str | None]) -> None:
        self.answers = answers
        self.environments: list[dict[str, str] | None] = []

    def __call__(self, command, **options):  # type: ignore[no-untyped-def]
        if command[:2] != ["git", "fetch"]:
            return real_run(command, **options)
        self.environments.append(options.get("env"))
        stderr = self.answers[len(self.environments) - 1]
        if stderr is None:
            return real_run(command, **options)
        return subprocess.CompletedProcess(command, 128, "", stderr)


@pytest.fixture(autouse=True)
def own_ssh_left_alone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No ssh command of the machine's own, in the environment or in git's configuration."""
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    monkeypatch.delenv("GIT_SSH", raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-global-config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    path = tmp_path / "checkout"
    path.mkdir()
    git("init", "-q", cwd=path)
    git("remote", "add", "origin", "ssh://git@127.0.0.1:1/x.git", cwd=path)
    return path


def test_a_fetch_that_failed_on_the_connection_is_tried_once_more_and_the_run_says_so(
        made: Made, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    made.push({"backend/app.py": "a = 2\n"})
    fake = FakeFetch([CONNECTION_STDERR, None])
    monkeypatch.setattr(update.subprocess, "run", fake)
    lines, failures = made.run()
    assert failures == 0 and len(fake.environments) == 2
    assert re.fullmatch(r"retried tools/tool: fetch failed \(connection\) in \d+s, fetched again", lines[0])
    assert made.head(made.checkout) == made.head(made.upstream)
    assert made.record()["fetch_failures"] == 0


def test_a_fetch_another_git_process_got_ahead_of_is_tried_once_more_and_the_head_is_taken_in_the_same_run(
        made: Made, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    made.push({"backend/app.py": "a = 2\n"})
    fake = FakeFetch([REF_RACE_STDERR, None])
    monkeypatch.setattr(update.subprocess, "run", fake)
    lines, failures = made.run()
    assert failures == 0 and len(fake.environments) == 2
    assert re.fullmatch(r"retried tools/tool: fetch failed \(ref-race\) in \d+s, fetched again", lines[0])
    assert made.head(made.checkout) == made.head(made.upstream)


def test_a_fetch_that_failed_on_the_login_is_not_tried_again(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeFetch([LOGIN_STDERR])
    monkeypatch.setattr(update.subprocess, "run", fake)
    with pytest.raises(update.FetchError) as raised:
        update._fetch(checkout, "develop")
    assert raised.value.kind == fetch_errors.AUTHENTICATION and len(fake.environments) == 1


def test_a_fetch_that_fails_twice_on_the_connection_is_a_connection_failure(
        checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeFetch([CONNECTION_STDERR, CONNECTION_STDERR])
    monkeypatch.setattr(update.subprocess, "run", fake)
    with pytest.raises(update.FetchError) as raised:
        update._fetch(checkout, "develop")
    assert raised.value.kind == fetch_errors.CONNECTION and len(fake.environments) == 2


def test_a_fetch_that_runs_out_of_time_is_tried_once_more(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def silent(command, **options):  # type: ignore[no-untyped-def]
        if command[:2] != ["git", "fetch"]:
            return real_run(command, **options)
        calls.append(1)
        raise subprocess.TimeoutExpired(command, options["timeout"])

    monkeypatch.setattr(update.subprocess, "run", silent)
    with pytest.raises(update.FetchError) as raised:
        update._fetch(checkout, "develop")
    assert raised.value.kind == fetch_errors.CONNECTION and len(calls) == 2


def test_the_fetch_is_given_three_ssh_options_when_nothing_of_the_machine_names_the_ssh_command(
        checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeFetch([LOGIN_STDERR])
    monkeypatch.setattr(update.subprocess, "run", fake)
    with pytest.raises(update.FetchError):
        update._fetch(checkout, "develop")
    command = fake.environments[0]["GIT_SSH_COMMAND"]  # type: ignore[index]
    assert command == (f"ssh -o ConnectTimeout={update.SSH_CONNECT_TIMEOUT_S} "
                       f"-o ServerAliveInterval={update.SSH_ALIVE_INTERVAL_S} "
                       f"-o ServerAliveCountMax={update.SSH_ALIVE_COUNT}")


def test_the_machines_own_ssh_command_in_the_environment_is_left_alone(
        checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -i /x")
    fake = FakeFetch([LOGIN_STDERR])
    monkeypatch.setattr(update.subprocess, "run", fake)
    with pytest.raises(update.FetchError):
        update._fetch(checkout, "develop")
    assert fake.environments == [None]


def test_the_checkouts_own_ssh_command_in_its_git_configuration_is_left_alone(
        checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    git("config", "core.sshCommand", "ssh -i /x", cwd=checkout)
    fake = FakeFetch([LOGIN_STDERR])
    monkeypatch.setattr(update.subprocess, "run", fake)
    with pytest.raises(update.FetchError):
        update._fetch(checkout, "develop")
    assert fake.environments == [None]


def test_a_remote_that_accepts_and_never_answers_fails_in_seconds_not_in_the_fetch_time(
        checkout: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real ssh against a socket that accepts and says nothing, as a half-open connection does."""
    monkeypatch.setattr(update, "SSH_CONNECT_TIMEOUT_S", 1)
    with socket.socket() as quiet:
        quiet.bind(("127.0.0.1", 0))
        quiet.listen()
        git("remote", "set-url", "origin", f"ssh://git@127.0.0.1:{quiet.getsockname()[1]}/x.git", cwd=checkout)
        started = time.monotonic()
        with pytest.raises(update.FetchError) as raised:
            update._fetch(checkout, "develop")
        took_s = time.monotonic() - started
    print(f"fetch failed after {took_s:.1f} s")
    assert raised.value.kind == fetch_errors.CONNECTION
    assert took_s < update.FETCH_TIMEOUT_S / 4
