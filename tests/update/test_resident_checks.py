"""The machine-state checks an agent ships, started by `platform update` in a process of their own when a new commit came
in or the agent's output is old, and left in state/startup/<agent>/resident.txt; the scripts here are made-up ones that
log their calls."""
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Callable

import pytest

from agent_platform.update import resident_checks, resident_run, timing_log
from agent_platform.update._internal import due
from tool_checkout import Made, made  # noqa: F401  (the fixture)

# Logs the folder it ran in, prints one line with how many times it has run, and exits with the code in `exit-code`.
SCRIPT = """#!/bin/sh
echo "$PWD" >> "{calls}"
echo "disk ok run $(wc -l < "{calls}" | tr -d ' ')"
echo "something went wrong" >&2
exit $(cat "{exit_code}" 2>/dev/null || echo 0)
"""
OVER_AN_HOUR_S = due.MAX_AGE_S + 60
HANGING_SCRIPT = """#!/bin/sh
echo "$PWD" >> "{calls}"
sleep 30
"""
# Runs long enough for an update to return and another to start, then prints a line.
SLEEPING_SCRIPT = """#!/bin/sh
echo "$PWD" >> "{calls}"
sleep 2
echo slept
"""
# How long a test waits for a process the update started: far more than the made-up scripts take.
WAIT_S = 20
# The update's own stage of starting the checks must be well under this.
STARTED_WITHIN_S = 1


def wait_until(condition: Callable[[], bool], what: str) -> None:
    """Wait for `condition`, which a process the update started makes true."""
    deadline = time.monotonic() + WAIT_S
    while not condition():
        assert time.monotonic() < deadline, f"waited {WAIT_S} s for {what}"
        time.sleep(0.02)


class Agent:
    """An agent folder of the made-up platform with a resident-checks script, and the files that script is watched by."""

    def __init__(self, made: Made, script: str = SCRIPT, *, executable: bool = True) -> None:
        self.folder = made.platform.root / "agents" / "body"
        self.calls = made.platform.root.parent / "calls.txt"
        self.exit_code = made.platform.root.parent / "exit-code"
        self.output = made.platform.root / "state/startup/body/resident.txt"
        self.pid_file = made.platform.root / "state/startup/body" / resident_checks.PID_FILE
        script_path = self.folder / resident_checks.SCRIPT
        script_path.parent.mkdir(parents=True)
        script_path.write_text(script.format(calls=self.calls, exit_code=self.exit_code))
        script_path.chmod(0o755 if executable else 0o644)

    def runs(self) -> int:
        """How many times the script has run."""
        return len(self.calls.read_text().splitlines()) if self.calls.exists() else 0

    def wait_for_run(self, count: int) -> None:
        """Wait until the script has run `count` times and that run has ended: the process writes its pid file, then the
        script logs its call, then the output is put in place, then the pid file goes."""
        wait_until(lambda: self.runs() == count and not self.pid_file.exists(), f"run {count} of the checks to end")

    def age(self, seconds: float) -> None:
        """Make the output look as old as `seconds`."""
        then = time.time() - seconds
        os.utime(self.output, (then, then))


def test_a_run_that_pulls_a_new_commit_starts_the_checks_in_the_agents_folder_and_keeps_what_they_print(
        made: Made) -> None:
    agent = Agent(made)
    made.run()
    agent.wait_for_run(1)
    made.push({"docs/use.md": "use it\n"})
    lines, failures = made.run()
    assert failures == 0 and [line.split()[0] for line in lines] == ["pulled", "prepare", "started"]
    assert lines[-1] == "started agents/body: resident checks"
    agent.wait_for_run(2)
    assert agent.calls.read_text().splitlines()[-1] == str(agent.folder.resolve())
    assert agent.output.read_text() == "disk ok run 2\n"
    assert not agent.output.with_name("resident.txt.tmp").exists()


def test_the_update_returns_at_once_while_the_checks_go_on_and_their_file_is_written_later(made: Made) -> None:
    agent = Agent(made, SLEEPING_SCRIPT)
    made.run()
    line = json.loads((made.platform.root / timing_log.TIMING_FILE).read_text().splitlines()[0])
    stage = next(each for each in line["stages"] if each["stage"] == "resident-checks:body")
    assert stage["s"] < STARTED_WITHIN_S
    assert not agent.output.exists()
    wait_until(lambda: agent.output.exists() and not agent.pid_file.exists(), "the checks to write their file")
    assert agent.output.read_text() == "slept\n"


def test_the_seconds_of_starting_the_checks_are_a_stage_of_the_run_in_the_timing_log(made: Made) -> None:
    agent = Agent(made)
    made.run()
    agent.wait_for_run(1)
    line = json.loads((made.platform.root / timing_log.TIMING_FILE).read_text().splitlines()[0])
    stages = [each["stage"] for each in line["stages"] if each["repo"] is None]
    assert stages == ["lock", "reload", "resident-checks:body", "rotate"]
    assert all(each["s"] >= 0 for each in line["stages"])


def test_an_update_during_a_run_of_the_checks_does_not_start_a_second_one(made: Made) -> None:
    agent = Agent(made, SLEEPING_SCRIPT)
    made.run()
    wait_until(agent.pid_file.exists, "the checks to write their pid file")
    pid = agent.pid_file.read_text()
    lines, failures = made.run()
    assert failures == 0 and lines == []
    assert agent.pid_file.read_text() == pid
    wait_until(lambda: agent.output.exists() and not agent.pid_file.exists(), "the checks to end")
    assert agent.runs() == 1


def test_a_pid_file_of_a_process_that_is_gone_does_not_stop_the_checks(made: Made) -> None:
    agent = Agent(made)
    dead = subprocess.Popen(["true"])
    dead.wait()
    agent.pid_file.parent.mkdir(parents=True)
    agent.pid_file.write_text(f"{dead.pid}\n")
    made.run()
    agent.wait_for_run(1)
    assert agent.output.read_text() == "disk ok run 1\n"


def test_an_output_older_than_an_hour_is_made_again_without_a_new_commit(made: Made) -> None:
    agent = Agent(made)
    made.run()
    agent.wait_for_run(1)
    agent.age(OVER_AN_HOUR_S)
    made.run()
    agent.wait_for_run(2)
    assert agent.output.read_text() == "disk ok run 2\n"


def test_a_run_with_no_new_commit_and_a_fresh_output_does_not_start_the_checks(made: Made) -> None:
    agent = Agent(made)
    made.run()
    agent.wait_for_run(1)
    agent.age(59 * 60)
    before = agent.output.stat().st_mtime
    lines, _ = made.run()
    assert lines == [] and agent.runs() == 1 and agent.output.stat().st_mtime == before
    assert not agent.pid_file.exists()


def test_an_agent_without_the_script_is_left_alone(made: Made) -> None:
    (made.platform.root / "agents/empty").mkdir(parents=True)
    assert made.run() == ([], 0)


def test_a_script_without_execute_permission_is_still_run_with_its_interpreter(made: Made) -> None:
    agent = Agent(made, executable=False)
    lines, failures = made.run()
    assert failures == 0 and lines == ["started agents/body: resident checks"]
    agent.wait_for_run(1)
    assert agent.output.read_text() == "disk ok run 1\n"


def test_the_script_runs_with_the_interpreter_its_first_line_names(made: Made) -> None:
    agent = Agent(made, "#!/bin/echo marker\n", executable=False)
    made.run()
    script = agent.folder / resident_checks.SCRIPT
    wait_until(lambda: agent.output.exists() and not agent.pid_file.exists(), "the output of the echo interpreter")
    assert agent.output.read_text() == f"marker {script}\n"


def test_a_script_with_no_first_line_mark_runs_with_the_shell(tmp_path: Path) -> None:
    script = tmp_path / "check.sh"
    script.write_text("echo plain\n")
    assert resident_run.interpreter(script) == resident_run.DEFAULT_INTERPRETER


def test_a_script_that_exits_non_zero_leaves_a_file_that_says_so_and_nothing_of_the_one_before(made: Made) -> None:
    agent = Agent(made)
    made.run()
    agent.wait_for_run(1)
    agent.exit_code.write_text("3")
    agent.age(OVER_AN_HOUR_S)
    made.run()
    agent.wait_for_run(2)
    text = agent.output.read_text()
    assert text.splitlines()[0] == "resident_checks: failed (exit 3)"
    assert "disk ok" not in text and "something went wrong" in text


def test_a_script_that_runs_past_its_limit_is_stopped_and_leaves_a_file_that_says_so(
        made: Made, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(resident_checks, "TIMEOUT_S", 0.5)
    agent = Agent(made, HANGING_SCRIPT)
    started = time.monotonic()
    made.run()
    agent.wait_for_run(1)
    assert time.monotonic() - started < 10
    assert agent.output.read_text() == "resident_checks: failed (still running after 0.5 s, stopped)\n"


def test_the_checks_of_two_agents_each_leave_their_own_file(made: Made) -> None:
    agent = Agent(made)
    other = made.platform.root / "agents/other" / resident_checks.SCRIPT
    other.parent.mkdir(parents=True)
    other.write_text("#!/bin/sh\necho other\n")
    other.chmod(0o755)
    made.run()
    agent.wait_for_run(1)
    other_output = made.platform.root / "state/startup/other/resident.txt"
    wait_until(other_output.exists, "the checks of the other agent")
    assert other_output.read_text() == "other\n"
    assert agent.output.read_text() == "disk ok run 1\n"
