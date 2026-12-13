"""Made-up manifests, remotes, homes and platform roots shared by the tests."""
import os
import subprocess
from pathlib import Path

import pytest

from agent_platform.check._internal import tailscale_status
from agent_platform.core.platform import Platform

LAYOUT = """
version = 1
folders = ["manifest", "tools", "agents", "config", "secrets", "state", "references", "envs", "cache"]
roles = ["config", "secrets", "state", "references", "cache"]
envs = "envs"

[[link]]
at = ".local/bin/linked"
to = "tools/tool/bin/tool"

[[link]]
at = ".git-hooks/body"
to = "agents/body/hooks"

[[command]]
name = "tool"
tool = "tool"
run = ["tool"]
"""

SERVICES = """
[[service]]
label = "com.example.tool"
tool = "tool"
working_directory = "{root}/tools/tool"
program = ["{env}/bin/tool", "serve"]
logs = "{root}/state/tool/logs/serve"
keep_alive = true

[[service]]
label = "com.example.weekly"
tool = "plain"
working_directory = "{home}"
program = ["/bin/bash", "{root}/tools/plain/run.sh"]
logs = "{root}/state/plain/weekly"
keep_alive = false
calendar = { Weekday = 0, Hour = 0, Minute = 0 }
"""


def git(*args: str, cwd: Path | None = None) -> None:
    """Run git quietly, failing the test on error."""
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def remote(base: Path, name: str, branch: str, files: dict[str, str]) -> str:
    """A bare repository with one commit on `branch`, returned as a URL."""
    work = base / f"{name}-work"
    work.mkdir()
    for relative, text in files.items():
        (work / relative).parent.mkdir(parents=True, exist_ok=True)
        (work / relative).write_text(text)
    git("init", "-q", "-b", branch, cwd=work)
    git("add", ".", cwd=work)
    git("-c", "user.name=test", "-c", "user.email=noreply@github.com", "commit", "-q", "-m", "init", cwd=work)
    bare = base / f"{name}.git"
    git("clone", "-q", "--bare", str(work), str(bare))
    return f"file://{bare}"


@pytest.fixture(autouse=True)
def no_machine_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cut every test off this machine's git config: its hooksPath hook made each throwaway commit and push slow."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture(autouse=True)
def no_tailscale(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep every test off this machine's Tailscale: a check finds no command unless the test gives it one."""
    monkeypatch.setattr(tailscale_status, "COMMAND_NAME", "no-tailscale-in-tests")
    monkeypatch.setattr(tailscale_status, "APP_COMMAND", tmp_path / "no-tailscale-app")


@pytest.fixture()
def made_up(tmp_path: Path) -> tuple[Path, Platform]:
    """A manifest folder, remotes, a home and a platform root, all under tmp_path."""
    remotes = tmp_path / "remotes"
    remotes.mkdir()
    tool_url = remote(remotes, "tool", "develop", {
        "pyproject.toml": '[project]\nname = "tool"\nversion = "0"\nrequires-python = ">=3.11"\ndependencies = []\n'
                          '[project.optional-dependencies]\nmore = []\n[tool.uv]\npackage = false\n',
        "bin/tool": "#!/bin/sh\necho tool\n",
        "prepare.sh": 'echo "$AGENT_PLATFORM_ROOT|$UV_PROJECT_ENVIRONMENT" > prepared.txt\n',
    })
    plain_url = remote(remotes, "plain", "main", {"run.sh": "echo plain\n"})
    manifest_dir = tmp_path / "manifest"
    manifest_dir.mkdir()
    (manifest_dir / "layout.toml").write_text(LAYOUT)
    (manifest_dir / "services.toml").write_text(SERVICES)
    (manifest_dir / "repos.toml").write_text(
        # The tool's URL goes through this machine's rewrite (config/platform/clone.toml) on purpose.
        f'[[repo]]\nname = "tool"\nurl = "made-up:tool"\npath = "tools/tool"\nbranch = "develop"\nenv = true\n'
        f'prepare = ["sh", "prepare.sh"]\n\n'
        f'[[repo]]\nname = "plain"\nurl = "{plain_url}"\npath = "tools/plain"\nbranch = "main"\n\n'
    )
    home = tmp_path / "home"
    home.mkdir()
    platform = Platform(root=tmp_path / "root", home=home)
    (platform.root / "config/platform").mkdir(parents=True)
    (platform.root / "config/platform/clone.toml").write_text(
        f'[[rewrite]]\nfrom = "made-up:tool"\nto = "{tool_url}"\n')
    # The person's own body is declared beside the product's list, not in it.
    (platform.root / "config/platform/repos.toml").write_text(
        '[[repo]]\nname = "body"\nurl = "git@example.com:o/body.git"\npath = "agents/body"\nbranch = "master"\n'
        'adopt = "~/body"\n')
    return manifest_dir, platform
