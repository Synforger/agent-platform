"""What check says of a repository this machine stands still on purpose."""
import dataclasses
from pathlib import Path

import pytest

from agent_platform.check import check
from agent_platform.core.manifest import Manifest, RepoEntry
from agent_platform.core.platform import Platform
from conftest import git

REASON = "runs a fix until its merge is decided"


@pytest.fixture()
def detached(tmp_path: Path) -> tuple[RepoEntry, Platform]:
    """A checkout off its declared branch, as when a fix is run before its merge."""
    platform = Platform(root=tmp_path / "root", home=tmp_path / "home")
    checkout = platform.root / "tools/tool"
    checkout.mkdir(parents=True)
    git("init", "-q", "-b", "develop", cwd=checkout)
    git("-c", "user.name=test", "-c", "user.email=noreply@github.com", "commit", "-q", "--allow-empty", "-m", "one",
        cwd=checkout)
    git("checkout", "-q", "--detach", cwd=checkout)
    return RepoEntry(name="tool", url="x", path="tools/tool", branch="develop"), platform


def _manifest(repo: RepoEntry) -> Manifest:
    """A manifest that declares the one repository."""
    return Manifest(folders=(), roles=(), envs="envs", repos=(repo,))


def test_a_frozen_repository_off_its_branch_is_a_note_and_not_a_problem(detached: tuple[RepoEntry, Platform]) -> None:
    repo, platform = detached
    manifest = _manifest(dataclasses.replace(repo, freeze=REASON))
    assert check._repos(manifest, platform) == []
    assert check.update_notes(manifest, platform) == [f"repo frozen: tools/tool ({REASON}; do not move it)"]


def test_a_repository_off_its_branch_without_a_freeze_is_still_a_problem(detached: tuple[RepoEntry, Platform]) -> None:
    repo, platform = detached
    assert check._repos(_manifest(repo), platform) == ["repo on HEAD, want develop: tools/tool"]


def test_a_frozen_repository_that_is_missing_is_still_a_problem(tmp_path: Path) -> None:
    platform = Platform(root=tmp_path, home=tmp_path)
    repo = RepoEntry(name="tool", url="x", path="tools/tool", branch="develop", freeze=REASON)
    assert check._repos(_manifest(repo), platform) == ["repo missing: tools/tool"]
