"""The rerun mark: a run that finds it made or touched after the run began goes through everything once more, once."""
import json
import os
import time
from pathlib import Path

from agent_platform.update import timing_log, update
from agent_platform.update._internal import rerun_mark
from tool_checkout import Made, made  # noqa: F401  (the fixture)

# Lands a second commit upstream, as a merge would while the run is going, and then asks for a rerun; the file
# `landed` makes it do that in the first run only.
LAND_LATE = """cd "{upstream}" && [ -e "{landed}" ] || {{
  echo 'b = 2' > backend/late.py && git add . &&
  git -c user.name=t -c user.email=noreply@github.com commit -q -m late && git push -q origin develop &&
  touch "{landed}" "{mark}"; }}"""


def mark_path(made: Made) -> Path:
    return made.platform.root / rerun_mark.MARK_FILE


def timing_line_count(made: Made) -> int:
    """How many runs of the update have a line in the timing log."""
    path = made.platform.root / timing_log.TIMING_FILE
    return len([json.loads(line) for line in path.read_text().splitlines()])


def prepare_with(made: Made, script: str) -> None:
    """Make the tool's `prepare` run `script`."""
    made.declare(prepare=("sh", "-c", script))


def test_a_change_merged_during_the_run_is_taken_by_the_rerun_the_mark_asks_for(made: Made, tmp_path: Path) -> None:
    mark_path(made).parent.mkdir(parents=True)
    prepare_with(made, LAND_LATE.format(upstream=made.upstream, landed=tmp_path / "landed", mark=mark_path(made)))
    made.push({"backend/app.py": "a = 2\n"})
    lines, failures = made.run()
    assert failures == 0
    assert made.head(made.checkout) == made.head(made.upstream)
    rerun_at = next(index for index, line in enumerate(lines) if line.startswith("rerun   requested at "))
    assert lines[rerun_at].endswith(" during the run")
    assert any(line.startswith("pulled  tools/tool") for line in lines[rerun_at:])
    assert timing_line_count(made) == 2


def test_a_mark_made_before_the_run_began_does_not_ask_for_a_rerun(made: Made) -> None:
    mark_path(made).parent.mkdir(parents=True)
    mark_path(made).touch()
    long_ago = time.time() - 60
    os.utime(mark_path(made), (long_ago, long_ago))
    made.push({"backend/app.py": "a = 2\n"})
    lines, _ = made.run()
    assert not [line for line in lines if line.startswith("rerun")]
    assert timing_line_count(made) == 1


def test_no_mark_at_all_is_a_single_run(made: Made) -> None:
    made.push({"backend/app.py": "a = 2\n"})
    lines, _ = made.run()
    assert not [line for line in lines if line.startswith("rerun")]
    assert timing_line_count(made) == 1


def test_a_mark_made_during_the_rerun_does_not_start_a_third_run(made: Made, tmp_path: Path) -> None:
    mark_path(made).parent.mkdir(parents=True)
    runs = tmp_path / "prepare-runs"
    # Asks for a rerun every time it runs, and fails so that the next pass owes it again.
    prepare_with(made, f'echo ran >> "{runs}"; touch "{mark_path(made)}"; exit 1')
    made.push({"backend/app.py": "a = 2\n"})
    lines, failures = made.run()
    assert runs.read_text().splitlines() == ["ran", "ran"]
    assert failures == 2
    assert len([line for line in lines if line.startswith("rerun")]) == 1
    assert timing_line_count(made) == 2


def test_the_lines_of_both_passes_come_back_with_their_seconds(made: Made) -> None:
    mark_path(made).parent.mkdir(parents=True)
    prepare_with(made, f'touch "{mark_path(made)}"')
    made.push({"backend/app.py": "a = 2\n"})
    seconds: list[float] = []
    lines, _ = update.update(made.manifest, made.platform, launchctl=str(made.launchctl), gh=str(made.gh),
                             seconds=seconds)
    assert any(line.startswith("rerun") for line in lines)
    assert len(seconds) == len(lines)
