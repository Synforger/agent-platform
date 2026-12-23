"""Build a platform from a made-up manifest and made-up remotes, then check it."""
import dataclasses
import json
import os
import plistlib
import subprocess
from pathlib import Path

import pytest

from agent_platform.build import build
from agent_platform.check import check
from agent_platform.core.manifest import load
from agent_platform.core.platform import Platform

from conftest import git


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
    assert (platform.root / "tools/tool/prepared.txt").read_text() == f"{platform.root}|{platform.root / 'envs/tool'}\n"
    assert _files_under(platform.home) == []
    assert check.check_build(manifest, platform) == []


def test_staged_entry_points_carry_the_root(made_up: tuple[Path, Platform]) -> None:
    manifest_dir, platform = made_up
    manifest = load(manifest_dir, platform.root / "config/platform")
    build.build(manifest, platform, envs=False)
    staged = platform.staged_dir()

    service = plistlib.loads((staged / "launchd/com.example.tool.plist").read_bytes())
    assert service["EnvironmentVariables"]["AGENT_PLATFORM_ROOT"] == str(platform.root)
    assert "UV_PROJECT_ENVIRONMENT" not in service["EnvironmentVariables"]
    assert service["ProgramArguments"] == [str(platform.launcher_path()), str(platform.root / "envs/tool/bin/tool"), "serve"]
    assert service["StandardOutPath"] == str(platform.root / "state/tool/logs/serve.out")

    weekly = plistlib.loads((staged / "launchd/com.example.weekly.plist").read_bytes())
    assert "UV_PROJECT_ENVIRONMENT" not in weekly["EnvironmentVariables"]
    assert weekly["StartCalendarInterval"] == {"Weekday": 0, "Hour": 0, "Minute": 0}
    assert weekly["WorkingDirectory"] == str(platform.home)
    assert weekly["KeepAlive"] is False

    script = (staged / "bin/tool").read_text()
    assert f"exec '{platform.root / 'envs/tool/bin/tool'}' \"$@\"" in script
    assert "UV_PROJECT_ENVIRONMENT" not in script
    assert os.access(staged / "bin/tool", os.X_OK)

    links = json.loads((staged / "links.json").read_text())
    assert links[0] == {"at": str(platform.home / ".local/bin/linked"), "to": str(platform.root / "tools/tool/bin/tool")}


def test_check_names_a_missing_repo_and_a_wrong_branch(made_up: tuple[Path, Platform]) -> None:
    manifest_dir, platform = made_up
    manifest = load(manifest_dir, platform.root / "config/platform")
    build.build(manifest, platform, envs=False)
    git("-C", str(platform.root / "tools/tool"), "checkout", "-q", "-b", "other")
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


def test_a_persons_service_replaces_a_product_one(made_up: tuple[Path, Platform]) -> None:
    manifest_dir, platform = made_up
    (platform.root / "config/platform/services.toml").write_text(
        '[[service]]\nlabel = "com.example.old"\nreplaces = "com.example.tool"\ntool = "tool"\n'
        'working_directory = "{root}/cache/tool/old"\nprogram = ["{env}/bin/tool", "serve", "--port", "1"]\n'
        'logs = "{root}/state/tool/logs/old"\nkeep_alive = false\ninterval = 3600\n')
    manifest = load(manifest_dir, platform.root / "config/platform")

    build.build(manifest, platform, envs=False)

    assert [service.label for service in manifest.services] == ["com.example.weekly", "com.example.old"]
    staged = platform.staged_dir() / "launchd"
    assert not (staged / "com.example.tool.plist").exists()
    old = plistlib.loads((staged / "com.example.old.plist").read_bytes())
    assert old["StartInterval"] == 3600 and old["RunAtLoad"] is True and old["KeepAlive"] is False
    assert (platform.root / "cache/tool/old").is_dir() and (platform.root / "state/tool/logs").is_dir()


def test_a_persons_service_labelled_like_a_product_one_adds_to_it(made_up: tuple[Path, Platform]) -> None:
    manifest_dir, platform = made_up
    (platform.root / "config/platform/services.toml").write_text(
        '[[service]]\nlabel = "com.example.tool"\n\n'
        '[[service.tailscale]]\nmode = "serve"\nport = 443\ntarget = "http://127.0.0.1:1"\n')
    manifest = load(manifest_dir, platform.root / "config/platform")

    tool = next(service for service in manifest.services if service.label == "com.example.tool")
    assert [service.label for service in manifest.services].count("com.example.tool") == 1
    assert tool.program == ("{env}/bin/tool", "serve")
    assert [(opening.port, opening.path, opening.target) for opening in tool.tailscale] == [
        (443, "/", "http://127.0.0.1:1")]


def test_build_makes_service_folders_only_in_a_roles_folder(made_up: tuple[Path, Platform]) -> None:
    manifest_dir, platform = made_up
    (platform.root / "config/platform/services.toml").write_text(
        '[[service]]\nlabel = "com.example.body"\ntool = "body"\nworking_directory = "{root}/agents/body"\n'
        'program = ["/bin/true"]\nlogs = "{root}/state/body/logs/run"\nkeep_alive = true\n')

    build.build(load(manifest_dir, platform.root / "config/platform"), platform, envs=False)

    assert (platform.root / "state/body/logs").is_dir()
    assert not (platform.root / "agents/body").exists()  # the cutover moves the adopted body here


def test_a_persons_entry_adds_extras_to_a_product_repo(made_up: tuple[Path, Platform]) -> None:
    manifest_dir, platform = made_up
    personal = platform.root / "config/platform/repos.toml"
    personal.write_text(personal.read_text() + '\n[[repo]]\nname = "tool"\nextras = ["more"]\n')
    manifest = load(manifest_dir, platform.root / "config/platform")

    lines = build.build(manifest, platform)

    tool = next(repo for repo in manifest.repos if repo.name == "tool")
    assert (tool.url, tool.branch, tool.extras) == ("made-up:tool", "develop", ("more",))
    assert [repo.name for repo in manifest.repos] == ["tool", "plain", "body"]
    assert "env     envs/tool/ (+more)" in lines


def test_a_tool_with_an_environment_is_not_started_by_uv_run(made_up: tuple[Path, Platform]) -> None:
    manifest_dir, platform = made_up
    (platform.root / "config/platform/services.toml").write_text(
        '[[service]]\nlabel = "com.example.uv"\ntool = "tool"\nworking_directory = "{root}/tools/tool"\n'
        'program = ["{uv}", "run", "--project", "{root}/tools/tool", "tool"]\nlogs = "{root}/state/tool/logs/uv"\n'
        'keep_alive = true\n')
    manifest = load(manifest_dir, platform.root / "config/platform")

    with pytest.raises(build.BuildError, match=r"com.example.uv: tool has an environment, so start it from \{env\}/bin/"):
        build.build(manifest, platform, envs=False)


def test_a_tool_without_an_environment_has_no_env_to_start_from(made_up: tuple[Path, Platform]) -> None:
    manifest_dir, platform = made_up
    (platform.root / "config/platform/services.toml").write_text(
        '[[service]]\nlabel = "com.example.noenv"\ntool = "plain"\nworking_directory = "{home}"\n'
        'program = ["{env}/bin/plain"]\nlogs = "{root}/state/plain/noenv"\nkeep_alive = true\n')
    manifest = load(manifest_dir, platform.root / "config/platform")

    with pytest.raises(build.BuildError, match=r"com.example.noenv: plain has no environment for \{env\}"):
        build.build(manifest, platform, envs=False)


def test_a_service_with_a_permission_of_its_own_is_started_without_the_launcher(made_up: tuple[Path, Platform]) -> None:
    manifest_dir, platform = made_up
    (platform.root / "config/platform/services.toml").write_text(
        '[[service]]\nlabel = "com.example.backup"\ntool = "plain"\nworking_directory = "{home}"\n'
        'program = ["{root}/tools/plain/backup", "--once"]\nlogs = "{root}/state/plain/backup"\n'
        'keep_alive = true\nlauncher = false\n')
    manifest = load(manifest_dir, platform.root / "config/platform")

    build.build(manifest, platform, envs=False)

    staged = platform.staged_dir() / "launchd"
    backup = plistlib.loads((staged / "com.example.backup.plist").read_bytes())
    assert backup["ProgramArguments"] == [str(platform.root / "tools/plain/backup"), "--once"]
    tool = plistlib.loads((staged / "com.example.tool.plist").read_bytes())
    assert tool["ProgramArguments"][0] == str(platform.launcher_path())


def test_a_service_that_declares_a_process_type_gets_it_and_an_unknown_one_is_refused(
        made_up: tuple[Path, Platform]) -> None:
    manifest_dir, platform = made_up
    services = platform.root / "config/platform/services.toml"
    service = ('[[service]]\nlabel = "com.example.screen"\ntool = "plain"\nworking_directory = "{home}"\n'
               'program = ["{root}/tools/plain/screen"]\nlogs = "{root}/state/plain/screen"\nkeep_alive = true\n')
    services.write_text(service + 'process_type = "Interactive"\n')

    build.build(load(manifest_dir, platform.root / "config/platform"), platform, envs=False)

    staged = platform.staged_dir() / "launchd"
    assert plistlib.loads((staged / "com.example.screen.plist").read_bytes())["ProcessType"] == "Interactive"
    assert "ProcessType" not in plistlib.loads((staged / "com.example.tool.plist").read_bytes())

    services.write_text(service + 'process_type = "Urgent"\n')
    with pytest.raises(build.BuildError, match=r"com.example.screen: process_type 'Urgent' is not one of"):
        build.build(load(manifest_dir, platform.root / "config/platform"), platform, envs=False)


def test_build_runs_the_command_that_prepares_a_service(made_up: tuple[Path, Platform]) -> None:
    manifest_dir, platform = made_up
    declared = load(manifest_dir, platform.root / "config/platform")
    service = dataclasses.replace(declared.services[0], restart_on=("engine/",),
                                  prepare=("sh", "-c", 'pwd > "{root}/prepared-in.txt"'))
    (platform.root / "tools/tool").mkdir(parents=True)
    line = build.prepare_service(declared, platform, service)
    assert line.startswith(f"prepare {service.label} (")
    assert (platform.root / "prepared-in.txt").read_text().strip().endswith("/tools/tool")
    with pytest.raises(build.BuildError, match=f"prepare {service.label}: false exited 1"):
        build.prepare_service(declared, platform, dataclasses.replace(service, prepare=("false",)))
