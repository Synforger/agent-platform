"""Tell a failed `git fetch` that never reached the remote from one the remote refused.

Called by update.py; it reads no file and runs nothing, so the tests call it directly.
"""
CONNECTION = "connection"
AUTHENTICATION = "authentication"
REF_RACE = "ref-race"
OTHER = "other"

# What git and ssh print when the connection dropped, timed out or never formed. Checked first: ssh adds
# "Please make sure you have the correct access rights" to these as well as to a refused key.
_CONNECTION_SIGNS = (
    "connection timed out", "operation timed out", "connection reset", "connection closed", "connection refused",
    "kex_exchange_identification", "ssh_exchange_identification", "could not resolve host", "network is unreachable",
    "no route to host", "broken pipe", "failed to connect",
)
_AUTHENTICATION_SIGNS = (
    "permission denied", "authentication failed", "invalid username or password", "could not read username",
    "host key verification failed", "requested url returned error: 403", "requested url returned error: 401",
)

# What git prints when another git process moved, or was writing, the same ref between this fetch's look and its write.
_REF_RACE_SIGNS = ("cannot lock ref",)

# The kinds that a second try right away can get past: nothing has to be mended first.
WORTH_A_SECOND_TRY = (CONNECTION, REF_RACE)


def classify(stderr: str) -> str:
    """`connection`, `authentication`, `ref-race` or `other` (a wrong URL, anything else) for a fetch's stderr."""
    text = stderr.lower()
    if any(sign in text for sign in _CONNECTION_SIGNS):
        return CONNECTION
    if any(sign in text for sign in _AUTHENTICATION_SIGNS):
        return AUTHENTICATION
    if any(sign in text for sign in _REF_RACE_SIGNS):
        return REF_RACE
    return OTHER
