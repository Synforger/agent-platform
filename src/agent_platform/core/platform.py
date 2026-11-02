"""Where things are in one platform: the root, the user's home, and the paths built from them.

Used by build, render, check and the cutover; it computes paths only and touches no file.
"""
from dataclasses import dataclass
from pathlib import Path

from agent_platform.core.manifest import Manifest, RepoEntry

STAGED = "state/platform/staged"
# In state, not envs: losing this file makes the machine grant every permission again, so it is not something to rebuild.
LAUNCHER = "state/platform/launcher/agent-platform"


@dataclass(frozen=True)
class Platform:
    """A platform root on a machine, with the home whose entry points lead into it."""

    root: Path
    home: Path

    def repo_dir(self, repo: RepoEntry) -> Path:
        """Where a repository sits in the platform."""
        return self.root / repo.path

    def env_dir(self, manifest: Manifest, tool: str) -> Path:
        """A tool's environment folder."""
        return self.root / manifest.envs / tool

    def role_dir(self, role: str, tool: str) -> Path:
        """A tool's folder for one role (config, state, ...)."""
        return self.root / role / tool

    def staged_dir(self) -> Path:
        """Where `build` writes what `cutover` installs."""
        return self.root / STAGED

    def launcher_path(self) -> Path:
        """The program launchd starts every service through, the name macOS asks for permissions under."""
        return self.root / LAUNCHER

    def in_home(self, relative: str) -> Path:
        """A path given relative to the user's home (a leading `~/` is accepted)."""
        return self.home / relative.removeprefix("~/")

    def expand(self, text: str, uv: str = "uv", env: Path | None = None) -> str:
        """Fill the {root}, {home}, {uv} and {env} (the tool's environment) placeholders of a manifest value."""
        text = text.replace("{root}", str(self.root)).replace("{home}", str(self.home)).replace("{uv}", uv)
        return text.replace("{env}", str(env)) if env is not None else text
