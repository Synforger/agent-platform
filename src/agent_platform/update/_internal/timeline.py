"""The lines one `platform update` makes, in order, each with the seconds its stage took, and the seconds of every
stage measured with `measure` whether it made a line or not.

Called by update.py and by timing_log.py. A stage is one piece of work (the fetch and move of a checkout, one step it
owed, the services' reload); the lines it adds take the time since the stage before it ended.
"""
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Callable, Iterator

from agent_platform.update._internal.command_cost import CommandCost


@dataclass(frozen=True)
class StageTime:
    """Seconds one named stage took: `repo` is the repository's name, or None for a stage that belongs to no repository."""

    repo: str | None
    stage: str
    seconds: float
    # What the commands of the stage cost, for a stage that runs commands under `time -l` (verify).
    cost: CommandCost | None = None


class Timeline:
    """Lines and, beside each, the seconds the stage that made it took."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.lines: list[str] = []
        self.seconds: list[float] = []
        self.stage_times: list[StageTime] = []
        self._clock = clock
        self._started = clock()
        self._ended = self._started

    def add(self, lines: list[str]) -> None:
        """Add the lines of the stage that has just ended; they share the time it took. A stage with no line leaves its
        time to the next stage that has one."""
        if not lines:
            return
        now = self._clock()
        self.lines += lines
        self.seconds += [now - self._ended] * len(lines)
        self._ended = now

    def replace_with(self, lines: list[str]) -> None:
        """Drop what was added and add `lines` instead, as one stage that took all the time since the timeline began."""
        self.lines, self.seconds = [], []
        self._ended = self._started
        self.add(lines)

    def add_all(self, other: "Timeline") -> None:
        """Add the lines and the measured stages of another timeline as they are, and start the next stage from now."""
        self.lines += other.lines
        self.seconds += other.seconds
        self.stage_times += other.stage_times
        self._ended = self._clock()

    def record(self, repo: str | None, stage: str, seconds: float) -> None:
        """Add the seconds of a stage that was measured elsewhere (on another thread), as `measure` would have."""
        self.stage_times.append(StageTime(repo, stage, seconds))

    def resume(self) -> None:
        """Count from now as though the stages measured so far were all the time spent: the wait for other work
        since they ended counts neither in the seconds of the next line nor in a `replace_with`."""
        spent_s = sum(each.seconds for each in self.stage_times)
        self._started = self._ended = self._clock() - spent_s

    def add_cost(self, repo: str | None, stage: str, cost: CommandCost | None) -> None:
        """Put the cost of the commands of a stage already measured on its entry; nothing for no cost or no such stage."""
        if cost is None:
            return
        for index in range(len(self.stage_times) - 1, -1, -1):
            each = self.stage_times[index]
            if each.repo == repo and each.stage == stage:
                self.stage_times[index] = replace(each, cost=cost)
                return

    @contextmanager
    def measure(self, repo: str | None, stage: str) -> Iterator[None]:
        """Measure the body as the stage `stage` of `repo`, also when it raises. It adds no line and takes no part of
        the time a line's stage is given, so what a stage without a line spends is still told."""
        started = self._clock()
        try:
            yield
        finally:
            self.stage_times.append(StageTime(repo, stage, self._clock() - started))

    def elapsed_s(self) -> float:
        """Seconds since this timeline began."""
        return self._clock() - self._started
