"""Hold the count of test files a runner runs at a time, claimed on the machine's platform folder while the run lasts.

Called by run_bats.py and run_scripts.py, so both choose their count the same way: from the CPUs, the machine's load
line (load_line.py) and the claims of the other runners (heavy_claim.py), by the rules of parallel_rules.py.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator
from pathlib import Path

import heavy_claim
import load_line
import parallel_rules

PLATFORM_VARIABLE = "AGENT_PLATFORM_ROOT"
CLAIMS_FOLDER = Path("state/platform/heavy-claims")


@contextlib.contextmanager
def held_parallel(requested_jobs: int | None) -> Iterator[int]:
    """The files to run at a time, claimed on the machine's platform folder while the run lasts when there is one."""
    cores = os.cpu_count() or 1
    platform = os.environ.get(PLATFORM_VARIABLE, "")
    if not platform:
        yield requested_jobs or cores
        return
    platform_root = Path(platform)
    if requested_jobs:
        def choose(claimed_by_others: int) -> int:
            return requested_jobs
    else:
        line_state = load_line.read_line_state(platform_root)

        def choose(claimed_by_others: int) -> int:
            return parallel_rules.choose_parallel(cores, cores, line_state, claimed_by_others)
    with heavy_claim.HeavyClaim(platform_root / CLAIMS_FOLDER, choose) as claim:
        yield claim.parallel
