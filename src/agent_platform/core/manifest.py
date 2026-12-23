"""Load the platform's manifest files (layout.toml, repos.toml, services.toml, load-line.toml) into plain values.

Called by the command entry (__main__.py) and by the tests; nothing here writes.
"""
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

# The two ways Tailscale opens a port: to the tailnet only, or to the whole internet as well.
TAILSCALE_MODES = ("serve", "funnel")
HIGHEST_PORT = 65535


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
    # Only a head whose GitHub Actions have all finished green is taken. A head that a pull request made, with the same
    # tree as that pull request's head whose runs are all green, counts as green without waiting for its own runs.
    require_ci: bool = False
    # Commands run in a fresh checkout of the new head before it is taken; every one must exit 0.
    verify: tuple[tuple[str, ...], ...] = ()
    # Commands a full check of a head runs besides `verify` (the long ones). `platform update` never reads them: a
    # person or a nightly run starts them in a fresh checkout of the head.
    verify_full: tuple[tuple[str, ...], ...] = ()
    # A command run in the checkout after a move (such as re-arming the tool's entry points); if it fails the checkout
    # goes back to where it was. For a tool without an environment or services.
    activate: tuple[str, ...] = ()
    # A command `platform check` runs in the checkout to ask the tool whether this machine is set up to use it (such as
    # another tool's configuration calling the tool's entry points). It exits 0 when all is well; otherwise every line
    # it prints is a problem.
    check: tuple[str, ...] = ()
    # This machine leaves the repository where it is, for the reason given (set in config/platform/repos.toml).
    freeze: str | None = None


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
class TailscaleOpening:
    """One path Tailscale opens on a port of this machine, and where it hands the requests."""

    # "serve" (the tailnet only) or "funnel" (the internet too).
    mode: str
    # The port the outside connects to.
    port: int
    # Where the requests go, as `tailscale serve status` writes it (such as "http://127.0.0.1:8000").
    target: str
    path: str = "/"


@dataclass(frozen=True)
class OutsideOpening:
    """An opening answered by something that is not a service declared here, with the reason it is open."""

    opening: TailscaleOpening
    reason: str

    def __post_init__(self) -> None:
        _check_opening("[[tailscale]]", self.opening)
        if not self.reason.strip():
            raise ValueError(f"[[tailscale]] port {self.opening.port} path {self.opening.path}: a reason is needed, "
                             f"so that `platform check` can say why it is open")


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
    # A command that exits 0 while the service is busy: a restart or a reload of its plist then waits for a later run.
    # Unset, the repository's own `hold_restart` (the repository named by `tool`) applies.
    hold_restart: tuple[str, ...] = ()
    # The paths of the tool's checkout whose change restarts this service, for one that shares a checkout with another
    # program. With them the repository's `restart_on` no longer restarts it. Unset, the repository's apply.
    restart_on: tuple[str, ...] = ()
    # A command run in the tool's checkout before such a restart (and by `platform build`), such as compiling the program.
    prepare: tuple[str, ...] = ()
    # A reason: this machine keeps the service out of launchd on purpose. Nothing here loads or restarts it, and check
    # says the reason instead of naming it as down.
    stopped: str | None = None
    # The openings Tailscale has to this service. `platform check` compares them with what is open; nothing here
    # opens or closes one.
    tailscale: tuple[TailscaleOpening, ...] = ()

    def __post_init__(self) -> None:
        if self.stopped is not None and not self.stopped.strip():
            raise ValueError(f"service {self.label}: stopped needs a reason, so that `platform check` can say why it is down")
        if self.prepare and not self.restart_on:
            raise ValueError(f"service {self.label}: prepare needs restart_on, the paths whose change runs it")
        for opening in self.tailscale:
            _check_opening(f"service {self.label}: tailscale", opening)

    def restarts_alone(self) -> bool:
        """Whether its own `restart_on` decides its restarts, and not its repository's."""
        return bool(self.restart_on)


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
    outside_openings: tuple[OutsideOpening, ...] = field(default_factory=tuple)
    # load-line.toml with the machine's own laid over it key by key, as read: the tools read the files
    # themselves, and `platform check` says what is wrong with the shape.
    load_line: dict[str, dict] = field(default_factory=dict)
    # Keys the files set that this code's entries have no field for, as "repo <name>: <key>": they were left out of the
    # entries. A newer manifest read by older code lands here; `platform check` names them, `platform update` goes on.
    unknown_keys: tuple[str, ...] = field(default_factory=tuple)


def load(manifest_dir: Path, personal_dir: Path | None = None) -> Manifest:
    """Read the manifest files in `manifest_dir`, adding the person's own repos and services from `personal_dir`.

    The person's files (<root>/config/platform/repos.toml and services.toml) hold what is not part of the
    product: agents' bodies and tools kept only on that machine. A person's repo entry named like a product one
    adds to it (e.g. the `extras` that machine uses), and so does a person's service labelled like a product one
    (e.g. the Tailscale openings that machine has to it). A person's service that `replaces` a product service's
    label stands in for it (e.g. the same tool under the label and port that machine already runs). The person's
    load-line.toml changes single keys of the product's.
    """
    layout = _read(manifest_dir / "layout.toml")
    repos = _merged(_entries("repo", manifest_dir / "repos.toml"),
                    _entries("repo", personal_dir and personal_dir / "repos.toml"))
    personal_services = _entries("service", personal_dir and personal_dir / "services.toml")
    replaced = {entry["replaces"] for entry in personal_services if entry.get("replaces")}
    services = _merged([entry for entry in _entries("service", manifest_dir / "services.toml")
                        if entry["label"] not in replaced], personal_services, key="label")
    unknown: list[str] = []
    return Manifest(
        folders=tuple(layout["folders"]),
        roles=tuple(layout["roles"]),
        envs=layout["envs"],
        repos=tuple(_repo(entry, unknown) for entry in repos),
        links=tuple(LinkEntry(**_known(LinkEntry, entry, f"link {entry.get('at')}", unknown))
                    for entry in layout.get("link", [])),
        commands=tuple(CommandEntry(name=entry["name"], tool=entry["tool"], run=tuple(entry["run"]))
                       for entry in layout.get("command", [])),
        services=tuple(_service(entry, unknown) for entry in services),
        outside_openings=tuple(_outside_opening(entry) for entry in _entries(
            "tailscale", manifest_dir / "services.toml", personal_dir and personal_dir / "services.toml")),
        load_line=_laid_over(_read(manifest_dir / "load-line.toml"),
                             _read(personal_dir / "load-line.toml") if personal_dir else {}),
        unknown_keys=_collected(unknown),
    )


def _known(kind: type, entry: dict, where: str, unknown: list[str]) -> dict:
    """The keys of `entry` that `kind` has a field for; each other key is added to `unknown` as "<where>: <key>"."""
    names = {each.name for each in fields(kind)}
    unknown += [f"{where}: {key}" for key in entry if key not in names]
    return {key: value for key, value in entry.items() if key in names}


def _collected(unknown: list[str]) -> tuple[str, ...]:
    """The unknown keys in the order found, each once (a key of a repository both files set is found twice)."""
    return tuple(dict.fromkeys(unknown))


def _service(entry: dict, unknown: list[str]) -> ServiceEntry:
    """One `[[service]]` table, with its `[[service.tailscale]]` tables, as a ServiceEntry."""
    # An opening keeps refusing a key it does not know: one left out would change what is open to the outside.
    openings = tuple(TailscaleOpening(**opening) for opening in entry.get("tailscale", ()))
    entry = _known(ServiceEntry, entry, f"service {entry.get('label')}", unknown)
    lists = {key: tuple(entry.get(key, ())) for key in ("hold_restart", "restart_on", "prepare")}
    return ServiceEntry(**{**entry, **lists, "program": tuple(entry["program"]), "tailscale": openings})


def _outside_opening(entry: dict) -> OutsideOpening:
    """One top-level `[[tailscale]]` table as an OutsideOpening (a key it does not know is refused, as on a service's opening)."""
    table = dict(entry)
    reason = table.pop("reason", "")
    return OutsideOpening(TailscaleOpening(**table), reason)


def _check_opening(where: str, opening: TailscaleOpening) -> None:
    """Refuse a declared opening that could not match an open one; `where` starts the message."""
    if opening.mode not in TAILSCALE_MODES:
        raise ValueError(f"{where} mode {opening.mode!r}, want one of {', '.join(TAILSCALE_MODES)}")
    if type(opening.port) is not int or not 0 < opening.port <= HIGHEST_PORT:
        raise ValueError(f"{where} port {opening.port!r}, want a number from 1 to {HIGHEST_PORT}")
    if not opening.path.startswith("/"):
        raise ValueError(f"{where} path {opening.path!r}, want one starting with /")
    if not opening.target.strip():
        raise ValueError(f"{where} target is empty")


def _repo(entry: dict, unknown: list[str]) -> RepoEntry:
    """One `[[repo]]` table as a RepoEntry; a `freeze` without a reason is refused."""
    if "freeze" in entry and not str(entry["freeze"]).strip():
        raise ValueError(f"repo {entry['name']}: freeze needs a reason, so that `platform check` can say why it stands still")
    lists = {key: tuple(entry.get(key, ())) for key in ("prepare", "extras", "restart_on", "restart_ignore",
                                                         "hold_restart", "activate", "check")}
    verified = {key: tuple(tuple(command) for command in entry.get(key, ())) for key in ("verify", "verify_full")}
    return RepoEntry(**{**_known(RepoEntry, entry, f"repo {entry['name']}", unknown), **lists, **verified})


def _merged(product: list[dict], personal: list[dict], *, key: str = "name") -> list[dict]:
    """The product's entries with a person's entries of the same `key` laid over them, then the person's own."""
    by_key = {entry[key]: entry for entry in personal}
    merged = [{**entry, **by_key.pop(entry[key], {})} for entry in product]
    return merged + [entry for entry in personal if entry[key] in by_key]


def _laid_over(product: dict, personal: dict) -> dict:
    """The product's tables with each key a person sets replacing the product's, then the person's own tables.

    A value that is not a table is kept as it is, for check to name.
    """
    laid = {}
    for name in [*product, *(name for name in personal if name not in product)]:
        product_table, personal_table = product.get(name), personal.get(name)
        if isinstance(product_table, dict) and isinstance(personal_table, dict):
            laid[name] = {**product_table, **personal_table}
        else:
            laid[name] = personal_table if name in personal else product_table
    return laid


def _entries(key: str, *paths: Path | None) -> list[dict]:
    """The `[[key]]` tables of every given file, in order (missing files add nothing)."""
    return [entry for path in paths if path for entry in _read(path).get(key, [])]


def _read(path: Path) -> dict:
    """One TOML file as a dict (an absent file reads as empty)."""
    if not path.is_file():
        return {}
    with path.open("rb") as handle:
        return tomllib.load(handle)
