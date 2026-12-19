"""The order `platform update` takes its repositories in, once their fetches are done.

Called by update.py. A repository whose branch has a new head goes first, the newest head first, so a change merged
a minute ago is not kept waiting behind the ones with nothing to take. The rest follow in the manifest's order, and
then the ones with a new head that ask for `verify` commands, since those run for minutes and would hold back every
repository behind them. The repository holding this code goes last, whatever it has: taking it may change what the run
does after it.
"""

# The name, in repos.toml, of the repository this code is in.
OWN_REPO = "manifest"


def processing_order(names: list[str], committed_at: dict[str, int], verified: frozenset[str] = frozenset()) -> list[str]:
    """`names` (the manifest's order) in the order they are taken; `committed_at` holds, for each repository with a new
    head, the time its commit was made (seconds since the epoch); `verified` holds the repositories that declare
    `verify` commands."""
    with_head = sorted((name for name in names if name in committed_at and name != OWN_REPO),
                       key=lambda name: -committed_at[name])
    quick_first = [name for name in with_head if name not in verified]
    the_rest = [name for name in names if name not in committed_at and name != OWN_REPO]
    slow_last = [name for name in with_head if name in verified]
    return quick_first + the_rest + slow_last + [name for name in names if name == OWN_REPO]
