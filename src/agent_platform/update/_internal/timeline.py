"""The lines one `platform update` makes, in order, each with the seconds its stage took.

Called by update.py. A stage is one piece of work (the fetch and move of a checkout, one step it owed, the services'
reload); the lines it adds take the time since the stage before it ended.
"""
import time
from typing import Callable


class Timeline:
    """Lines and, beside each, the seconds the stage that made it took."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.lines: list[str] = []
        self.seconds: list[float] = []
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
        """Add the lines of another timeline as they are, and start the next stage from now."""
        self.lines += other.lines
        self.seconds += other.seconds
        self._ended = self._clock()

    def elapsed_s(self) -> float:
        """Seconds since this timeline began."""
        return self._clock() - self._started
