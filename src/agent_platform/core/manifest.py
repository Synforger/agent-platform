"""Load the platform's manifest files (layout.toml, repos.toml, services.toml) into plain values.

Called by the command entry (__main__.py) and by the tests; nothing here writes.
"""
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class RepoEntry:
    """One repository the platform holds."""

    name: str
    url: str
    path: str
    branch: str
    env: bool = False
    adopt: str | None = None
    prepare: tuple[str, ...] = ()
    template: str | None = None
    extras: tuple[str, ...] = ()
    auto_update: bool = False
    restart_on: tuple[str, ...] = ()
    restart_ignore: tuple[str, ...] = ()
    hold_restart: tuple[str, ...] = ()


@dataclass(frozen=True)
class LinkEntry:
    """A link in the user's home that points into the platform."""

    at: str
    to: str


@dataclass(frozen=True)
class CommandEntry:
    """A command written into ~/.local/bin that runs a tool's entry point in the tool's environment."""

    name: str
    tool: str
    run: tuple[str, ...]


@dataclass(frozen=True)
class ServiceEntry:
    """A resident service, rendered into a launchd plist."""

    label: str
    tool: str
    working_directory: str
    program: tuple[str, ...]
    logs: str
    keep_alive: bool
    calendar: dict[str, int] | None = None
    interval: int | None = None
    replaces: str | None = None
    # False for a service that holds a permission of its own (such as Full Disk Access given to its binary): it is
    # started directly, since under the launcher macOS would judge it by the launcher's permissions instead.
    launcher: bool = True
    # launchd's ProcessType. Unset keeps launchd's default; "Interactive" keeps a service that the operator is
    # looking at from being put behind other work when CPU and memory run short.
    process_type: str | None = None


@dataclass(frozen=True)
class Manifest:
    """Everything the manifest files declare."""

    folders: tuple[str, ...]
    roles: tuple[str, ...]
    envs: str
    repos: tuple[RepoEntry, ...]
    links: tuple[LinkEntry, ...] = field(default_factory=tuple)
    commands: tuple[CommandEntry, ...] = field(default_factory=tuple)
    services: tuple[ServiceEntry, ...] = field(default_factory=tuple)


def load(manifest_dir: Path, personal_dir: Path | None = None) -> Manifest:
    """Read the manifest files in `manifest_dir`, adding the person's own repos and services from `personal_dir`.

    The person's files (<root>/config/platform/repos.toml and services.toml) hold what is not part of the
    product: agents' bodies and tools kept only on that machine. A person's repo entry named like a product one
    adds to it (e.g. the `extras` that machine uses), and a person's service that `replaces` a product service's
    label stands in for it (e.g. the same tool under the label and port that machine already runs).
    """
    layout = _read(manifest_dir / "layout.toml")
    repos = _merged(_entries("repo", manifest_dir / "repos.toml"),
                    _entries("repo", personal_dir and personal_dir / "repos.toml"))
    personal_services = _entries("service", personal_dir and personal_dir / "services.toml")
    replaced = {entry["replaces"] for entry in personal_services if entry.get("replaces")}
    services = [entry for entry in _entries("service", manifest_dir / "services.toml")
                if entry["label"] not in replaced] + personal_services
    return Manifest(
        folders=tuple(layout["folders"]),
        roles=tuple(layout["roles"]),
        envs=layout["envs"],
        repos=tuple(RepoEntry(**{**entry, **{key: tuple(entry.get(key, ()))
                                             for key in ("prepare", "extras", "restart_on", "restart_ignore",
                                                         "hold_restart")}})
                    for entry in repos),
        links=tuple(LinkEntry(**entry) for entry in layout.get("link", [])),
        commands=tuple(CommandEntry(name=entry["name"], tool=entry["tool"], run=tuple(entry["run"]))
                       for entry in layout.get("command", [])),
        services=tuple(ServiceEntry(**{**entry, "program": tuple(entry["program"])}) for entry in services),
    )


def _merged(product: list[dict], personal: list[dict]) -> list[dict]:
    """The product's repos with a person's same-named entries laid over them, then the person's own repos."""
    by_name = {entry["name"]: entry for entry in personal}
    merged = [{**entry, **by_name.pop(entry["name"], {})} for entry in product]
    return merged + [entry for entry in personal if entry["name"] in by_name]


def _entries(key: str, *paths: Path | None) -> list[dict]:
    """The `[[key]]` tables of every given file, in order (missing files add nothing)."""
    return [entry for path in paths if path for entry in _read(path).get(key, [])]


def _read(path: Path) -> dict:
    """One TOML file as a dict (an absent file reads as empty)."""
    if not path.is_file():
        return {}
    with path.open("rb") as handle:
        return tomllib.load(handle)
