"""What check says when a repository declares its own `check` command: silence on exit 0, one problem per printed line."""
from pathlib import Path

import pytest

from agent_platform.check import check
from agent_platform.core.manifest import Manifest, load
from agent_platform.core.platform import Platform

SCRIPT = "tool-check.sh"


def _declare(made_up: tuple[Path, Platform], script: str, *, check_line: str | None = None,
             is_checked_out: bool = True) -> tuple[Manifest, Platform]:
    """Give the `plain` repository a check command (a shell script in its checkout) and load the manifest."""
    manifest_dir, platform = made_up
    folder = platform.root / "tools/plain"
    if is_checked_out:
        (folder / ".git").mkdir(parents=True)
        (folder / SCRIPT).write_text(script)
    declared = check_line or f'check = ["sh", "{SCRIPT}"]'
    personal = platform.root / "config/platform/repos.toml"
    personal.write_text(personal.read_text() + f'\n[[repo]]\nname = "plain"\n{declared}\n')
    return load(manifest_dir, platform.root / "config/platform"), platform


def test_a_check_that_exits_0_says_nothing(made_up: tuple[Path, Platform]) -> None:
    manifest, platform = _declare(made_up, "echo all fine\nexit 0\n")
    assert check._tool_checks(manifest, platform) == []


def test_each_printed_line_of_a_failed_check_is_a_problem(made_up: tuple[Path, Platform]) -> None:
    manifest, platform = _declare(made_up, "echo 'key a missing'\necho\necho 'key b missing'\nexit 1\n")
    assert check._tool_checks(manifest, platform) == ["tool check: tools/plain: key a missing",
                                                      "tool check: tools/plain: key b missing"]


def test_a_failed_check_with_no_lines_is_named_with_its_error_output(made_up: tuple[Path, Platform]) -> None:
    manifest, platform = _declare(made_up, "echo 'cannot read the file' >&2\nexit 2\n")
    assert check._tool_checks(manifest, platform) == [
        f"tool check: tools/plain: sh {SCRIPT} exited 2: cannot read the file"]


def test_a_check_that_cannot_start_is_named(made_up: tuple[Path, Platform]) -> None:
    manifest, platform = _declare(made_up, "", check_line='check = ["no-such-command-here"]')
    problems = check._tool_checks(manifest, platform)
    assert len(problems) == 1
    assert problems[0].startswith("tool check did not run: tools/plain (no-such-command-here:")


def test_a_check_past_its_time_is_stopped_and_named(made_up: tuple[Path, Platform],
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check, "TOOL_CHECK_TIMEOUT_S", 0.5)
    manifest, platform = _declare(made_up, "sleep 5\n")
    assert check._tool_checks(manifest, platform) == [
        f"tool check did not finish: tools/plain (sh {SCRIPT}: still running after 0.5 s, stopped)"]


def test_the_command_gets_the_root_and_runs_in_the_checkout(made_up: tuple[Path, Platform]) -> None:
    manifest, platform = _declare(made_up, 'echo "$1|$AGENT_PLATFORM_ROOT|$(pwd -P)"\nexit 1\n',
                                  check_line=f'check = ["sh", "{SCRIPT}", "{{root}}/config"]')
    root = platform.root
    assert check._tool_checks(manifest, platform) == [
        f"tool check: tools/plain: {root}/config|{root}|{(root / 'tools/plain').resolve()}"]


def test_a_repository_not_checked_out_is_left_to_the_missing_line(made_up: tuple[Path, Platform]) -> None:
    manifest, platform = _declare(made_up, "", is_checked_out=False)
    assert check._tool_checks(manifest, platform) == []


def test_the_build_check_includes_the_tool_checks(made_up: tuple[Path, Platform]) -> None:
    manifest, platform = _declare(made_up, "echo 'key a missing'\nexit 1\n")
    assert "tool check: tools/plain: key a missing" in check.check_build(manifest, platform)
