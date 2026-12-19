"""The report `/usr/bin/time -l` prints, read into a cost and added up."""
from agent_platform.update._internal import command_cost
from agent_platform.update._internal.command_cost import CommandCost

REPORT = """        1.50 real         0.50 user         0.25 sys
          3145728  maximum resident set size
                 0  average shared memory size
"""


def test_the_report_at_the_end_of_stderr_is_a_cost_and_the_rest_is_left() -> None:
    cost, rest = command_cost.split_report("warning: x\n" + REPORT)
    assert cost == CommandCost(max_rss_mb=3.0, user_s=0.5, sys_s=0.25) and rest == "warning: x\n"


def test_stderr_with_no_report_is_left_as_it_is() -> None:
    assert command_cost.split_report("time: command not found\n") == (None, "time: command not found\n")


def test_costs_are_added_in_seconds_and_the_largest_memory_is_kept() -> None:
    total = command_cost.total([CommandCost(10.0, 1.5, 0.5), CommandCost(40.5, 2.0, 0.25)])
    assert total == CommandCost(max_rss_mb=40.5, user_s=3.5, sys_s=0.75)
    assert command_cost.total([]) is None
