"""Build a platform from a made-up manifest and made-up remotes, then check it."""
import json
import os
import plistlib
import subprocess
from pathlib import Path

import pytest

from agent_platform import build, check
from agent_platform.manifest import load
from agent_platform.platform import Platform

LAYOUT = """
version = 1
folders = ["manifest", "tools", "agents", "config", "secrets", "state", "references", "envs", "cache"]
roles = ["config", "secrets", "state", "references", "cache"]
envs = "envs"

[[link]]
at = ".local/bin/tool"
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
program = ["{uv}", "run", "--project", "{root}/tools/tool", "tool", "serve"]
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


def _git(*args: str, cwd: Path | None = None) -> None:
    """Run git quietly, failing the test on error."""
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _remote(base: Path, name: str, branch: str, files: dict[str, str]) -> str:
    """A bare repository with one commit on `branch`, returned as a URL."""
    work = base / f"{name}-work"
    work.mkdir()
    for relative, text in files.items():
        (work / relative).parent.mkdir(parents=True, exist_ok=True)
        (work / relative).write_text(text)
    _git("init", "-q", "-b", branch, cwd=work)
    _git("add", ".", cwd=work)
    _git("-c", "user.name=test", "-c", "user.email=noreply@github.com", "commit", "-q", "-m", "init", cwd=work)
    bare = base / f"{name}.git"
    _git("clone", "-q", "--bare", str(work), str(bare))
    return f"file://{bare}"


@pytest.fixture()
def made_up(tmp_path: Path) -> tuple[Path, Platform]:
    """A manifest folder, remotes, a home and a platform root, all under tmp_path."""
    remotes = tmp_path / "remotes"
    remotes.mkdir()
    tool_url = _remote(remotes, "tool", "develop", {
        "pyproject.toml": '[project]\nname = "tool"\nversion = "0"\nrequires-python = ">=3.11"\ndependencies = []\n'
                          '[tool.uv]\npackage = false\n',
        "bin/tool": "#!/bin/sh\necho tool\n",
    })
    plain_url = _remote(remotes, "plain", "main", {"run.sh": "echo plain\n"})
    manifest_dir = tmp_path / "manifest"
    manifest_dir.mkdir()
    (manifest_dir / "layout.toml").write_text(LAYOUT)
    (manifest_dir / "services.toml").write_text(SERVICES)
    (manifest_dir / "repos.toml").write_text(
        # The tool's URL goes through this machine's rewrite (config/platform/clone.toml) on purpose.
        f'[[repo]]\nname = "tool"\nurl = "made-up:tool"\npath = "tools/tool"\nbranch = "develop"\nenv = true\n\n'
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


def _files_under(path: Path) -> list[Path]:
    """Every file and link under a folder."""
    return sorted(p for p in path.rglob("*") if p.is_file() or p.is_symlink())


def test_build_makes_a_whole_platform_and_writes_nothing_in_home(made_up: tuple[Path, Platform]) -> None:
    manifest_dir, platform = made_up
    manifest = load(manifest_dir, platform.root / "config/platform")

    lines = build.build(manifest, platform)

    assert any(line.startswith("clone   tools/tool") for line in lines)
    assert any(line.startswith("adopt   agents/body") for line in lines)
    assert not (platform.root / "agents/body").exists()
    assert (platform.root / "envs/tool/bin/python").exists()
    assert _files_under(platform.home) == []
    assert check.check_build(manifest, platform) == []


def test_staged_entry_points_carry_the_root(made_up: tuple[Path, Platform]) -> None:
    manifest_dir, platform = made_up
    manifest = load(manifest_dir, platform.root / "config/platform")
    build.build(manifest, platform, envs=False)
    staged = platform.staged_dir()

    service = plistlib.loads((staged / "launchd/com.example.tool.plist").read_bytes())
    assert service["EnvironmentVariables"]["AGENT_PLATFORM_ROOT"] == str(platform.root)
    assert service["EnvironmentVariables"]["UV_PROJECT_ENVIRONMENT"] == str(platform.root / "envs/tool")
    assert service["ProgramArguments"][2:4] == ["--project", str(platform.root / "tools/tool")]
    assert service["StandardOutPath"] == str(platform.root / "state/tool/logs/serve.out")

    weekly = plistlib.loads((staged / "launchd/com.example.weekly.plist").read_bytes())
    assert "UV_PROJECT_ENVIRONMENT" not in weekly["EnvironmentVariables"]
    assert weekly["StartCalendarInterval"] == {"Weekday": 0, "Hour": 0, "Minute": 0}
    assert weekly["WorkingDirectory"] == str(platform.home)
    assert weekly["KeepAlive"] is False

    script = (staged / "bin/tool").read_text()
    assert f"--project '{platform.root / 'tools/tool'}' 'tool' \"$@\"" in script
    assert os.access(staged / "bin/tool", os.X_OK)

    links = json.loads((staged / "links.json").read_text())
    assert links[0] == {"at": str(platform.home / ".local/bin/tool"), "to": str(platform.root / "tools/tool/bin/tool")}


def test_check_names_a_missing_repo_and_a_wrong_branch(made_up: tuple[Path, Platform]) -> None:
    manifest_dir, platform = made_up
    manifest = load(manifest_dir, platform.root / "config/platform")
    build.build(manifest, platform, envs=False)
    _git("-C", str(platform.root / "tools/tool"), "checkout", "-q", "-b", "other")
    subprocess.run(["rm", "-rf", str(platform.root / "tools/plain")], check=True)

    problems = check.check_build(manifest, platform)

    assert "repo on other, want develop: tools/tool" in problems
    assert "repo missing: tools/plain" in problems
    assert "env does not run: envs/tool/" in problems


def test_build_refuses_a_non_checkout_in_the_way(made_up: tuple[Path, Platform]) -> None:
    manifest_dir, platform = made_up
    (platform.root / "tools/plain").mkdir(parents=True)
    (platform.root / "tools/plain/stray.txt").write_text("x")

    with pytest.raises(build.BuildError, match="tools/plain exists and is not a git checkout"):
        build.build(load(manifest_dir, platform.root / "config/platform"), platform, envs=False)
