"""Compare what Tailscale has open with what is declared.

Called by check.py with the parsed answer of `tailscale serve status --json`; it reads no file and runs nothing, so
the tests call it directly.
"""
from agent_platform.core.manifest import OutsideOpening, ServiceEntry, TailscaleOpening

# The parts of the answer read here. "Foreground" holds, for each `serve` or `funnel` still running in a terminal,
# a configuration of the same shape.
_READ_PARTS = ("TCP", "Web", "AllowFunnel", "Foreground")


class StatusError(Exception):
    """What Tailscale has open cannot be told."""


def opened(status: object) -> set[TailscaleOpening]:
    """Every opening in Tailscale's answer; a StatusError for an answer holding anything not read here, since an
    opening could be in it."""
    try:
        configs = [status, *status.get("Foreground", {}).values()]
        for config in configs:
            unread = sorted(part for part, value in config.items() if value and part not in _READ_PARTS)
            if unread:
                raise StatusError(f"the status holds {', '.join(unread)}, which this check does not read")
        public = {address for config in configs for address, is_on in config.get("AllowFunnel", {}).items() if is_on}
        public_ports = {_port(address) for address in public}
        openings = set()
        for config in configs:
            for address, server in config.get("Web", {}).items():
                mode = "funnel" if address in public else "serve"
                openings.update(TailscaleOpening(mode, _port(address), _target(handler), path)
                                for path, handler in server.get("Handlers", {}).items())
            for port, handler in config.get("TCP", {}).items():
                # A web port's paths are under "Web"; any other port hands the connection on as it is.
                if handler.get("HTTPS") or handler.get("HTTP"):
                    continue
                mode = "funnel" if int(port) in public_ports else "serve"
                openings.add(TailscaleOpening(mode, int(port), _forward(handler)))
    except (AttributeError, TypeError, ValueError) as error:
        raise StatusError(f"the status is not in the shape this check reads ({error})") from error
    return openings


def problems(services: tuple[ServiceEntry, ...], outside: tuple[OutsideOpening, ...],
             open_now: set[TailscaleOpening]) -> list[str]:
    """One line for each opening declared nowhere, and for each declared one that is closed, unless the service that
    declares it is declared stopped."""
    expected = [(service.label, opening) for service in services if not service.stopped
                for opening in service.tailscale]
    expected += [("[[tailscale]]", entry.opening) for entry in outside]
    declared = {opening for service in services for opening in service.tailscale}
    declared.update(entry.opening for entry in outside)
    lines = [f"tailscale opening not declared: {_words(opening)} (add it as [[service.tailscale]] to the service "
             f"that answers it, or as [[tailscale]] with a reason when no service here does, or close it)"
             for opening in sorted(open_now - declared,
                                   key=lambda found: (found.port, found.path, found.mode, found.target))]
    lines += [f"tailscale opening declared but not open: {owner}: {_words(opening)}"
              for owner, opening in expected if opening not in open_now]
    return lines


def notes(outside: tuple[OutsideOpening, ...]) -> list[str]:
    """Why each opening that no service here answers is declared to be open."""
    return [f"tailscale opening of no service: {_words(entry.opening)} ({entry.reason})" for entry in outside]


def _port(address: str) -> int:
    """The port of a `<host>:<port>` key."""
    return int(address.rpartition(":")[2])


def _target(handler: dict) -> str:
    """Where a web path leads: the address it proxies to, else what it serves itself (`path:<folder>`, `text:...`)."""
    if "Proxy" in handler:
        return handler["Proxy"]
    return " ".join(f"{kind.lower()}:{value}" for kind, value in sorted(handler.items())) or "nothing"


def _forward(handler: dict) -> str:
    """Where a port that is not a web port hands its connections, as `tcp://<address>`."""
    address = handler.get("TCPForward")
    if not address:
        raise StatusError(f"the status holds a port of a kind this check does not read ({', '.join(sorted(handler))})")
    return f"{'tls-terminated-tcp' if handler.get('TerminateTLS') else 'tcp'}://{address}"


def _words(opening: TailscaleOpening) -> str:
    """An opening as a line names it, in the words of its declaration."""
    return f"{opening.mode} port {opening.port} path {opening.path} -> {opening.target}"
