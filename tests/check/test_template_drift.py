"""Count the files a repository lacks, changes and keeps against made-up templates in a made-up platform root."""
from pathlib import Path

import pytest

from agent_platform.check import check
from agent_platform import __main__ as cli
from agent_platform.check._internal import template_lists
from agent_platform.core.manifest import Manifest, RepoEntry
from agent_platform.core.platform import Platform

from conftest import git

SYNCED_PATHS = """
# files shipped to the repositories made from this template
.tooling/run.sh
docs/            # a whole folder
!local.md        # declared not synced
"""

PATH_LIST = """
# The files of the template, one on each line, written from a repository's root.
Taskfile.yml
.tooling/check.sh
docs/guide.md
!README.md  # task init decides
?.tooling/repo/notes.txt  # added when missing, the repository's own after
"""


def _write(base: Path, files: dict[str, str]) -> None:
    """Write files under a folder, making the folders between."""
    for relative, text in files.items():
        (base / relative).parent.mkdir(parents=True, exist_ok=True)
        (base / relative).write_text(text)


def _checkout(platform: Platform, path: str, files: dict[str, str]) -> None:
    """A git checkout at `path` in the platform holding these files."""
    folder = platform.root / path
    folder.mkdir(parents=True)
    git("init", "-q", cwd=folder)
    _write(folder, files)


def _agent_template(platform: Platform) -> None:
    """A template whose sync list is a `.synced-paths.txt`."""
    _checkout(platform, "tools/agent-template", {
        ".synced-paths.txt": SYNCED_PATHS,
        "src/.tooling/run.sh": "run\n",
        "src/docs/one.md": "one\n",
        "src/docs/two.md": "two\n",
        "src/local.md": "not synced\n",
    })


def _manifest(template: str | None = "agent-template") -> Manifest:
    """A manifest of one template and one repository made from `template`."""
    repos = (
        RepoEntry(name="agent-template", url="", path="tools/agent-template", branch="develop"),
        RepoEntry(name="personal-template", url="", path="tools/personal-template", branch="develop"),
        RepoEntry(name="derived", url="", path="tools/derived", branch="develop", template=template),
    )
    return Manifest(folders=(), roles=(), envs="envs", repos=repos)


def _platform(tmp_path: Path) -> Platform:
    """A platform root and home under tmp_path (nothing exists in them yet)."""
    return Platform(root=tmp_path / "root", home=tmp_path / "home")


def test_drift_counts_the_template_files_a_repository_lacks(tmp_path: Path) -> None:
    platform = _platform(tmp_path)
    _agent_template(platform)
    _checkout(platform, "tools/derived", {".tooling/run.sh": "run\n"})

    lines = check.drift_lines(_manifest(), platform)

    assert lines == ["template drift: tools/derived from agent-template: 2 missing, 0 differ, 1 same"]


def test_drift_counts_the_template_files_a_repository_changed(tmp_path: Path) -> None:
    platform = _platform(tmp_path)
    _agent_template(platform)
    _checkout(platform, "tools/derived", {".tooling/run.sh": "edited\n", "docs/one.md": "one\n", "docs/two.md": "2\n"})

    lines = check.drift_lines(_manifest(), platform)

    assert lines == ["template drift: tools/derived from agent-template: 0 missing, 2 differ, 1 same"]


def test_drift_counts_a_repository_that_keeps_every_template_file(tmp_path: Path) -> None:
    platform = _platform(tmp_path)
    _agent_template(platform)
    _checkout(platform, "tools/derived", {
        ".tooling/run.sh": "run\n", "docs/one.md": "one\n", "docs/two.md": "two\n", "local.md": "its own\n",
        "extra.md": "a file the template does not ship\n",
    })

    lines = check.drift_lines(_manifest(), platform)

    assert lines == ["template drift: tools/derived from agent-template: 0 missing, 0 differ, 3 same"]


def _personal_template(platform: Platform) -> None:
    """A template whose sync list is `_core/.tooling/template/paths.base.txt`."""
    _checkout(platform, "tools/personal-template", {
        "_core/.tooling/template/paths.base.txt": PATH_LIST,
        "_core/Taskfile.yml": "tasks\n",
        "_core/.tooling/check.sh": "check\n",
        "_core/docs/guide.md": "guide\n",
        "_core/README.md": "template readme\n",
        "_core/.tooling/repo/notes.txt": "notes\n",
        "_core/scripts/__pycache__/x.pyc": "x",
    })


def test_drift_reads_the_plain_lines_of_a_core_path_list(tmp_path: Path) -> None:
    platform = _platform(tmp_path)
    _personal_template(platform)
    _checkout(platform, "tools/derived", {"Taskfile.yml": "other\n", ".tooling/check.sh": "check\n",
                                          "README.md": "its own\n", ".tooling/repo/notes.txt": "its own\n"})

    lines = check.drift_lines(_manifest("personal-template"), platform)

    assert lines == ["template drift: tools/derived from personal-template: 1 missing, 1 differ, 1 same"]


def test_drift_leaves_out_the_files_a_repository_declares_its_own(tmp_path: Path) -> None:
    platform = _platform(tmp_path)
    _personal_template(platform)
    _checkout(platform, "tools/derived", {
        "Taskfile.yml": "other\n", ".tooling/check.sh": "check\n",
        ".tooling/repo/template-paths.txt": "# kept\n!Taskfile.yml  # this repository's own tasks\n!docs/guide.md  # x\n",
    })

    lines = check.drift_lines(_manifest("personal-template"), platform)

    assert lines == ["template drift: tools/derived from personal-template: 0 missing, 0 differ, 1 same"]


def test_check_reports_a_template_whose_list_it_cannot_read(tmp_path: Path) -> None:
    platform = _platform(tmp_path)
    _checkout(platform, "tools/personal-template", {"_core/scripts/install-core.sh": "--exclude=README.md\n"})
    _checkout(platform, "tools/derived", {})

    problems = check.check_build(_manifest("personal-template"), platform)

    assert ("template unusable for tools/derived: personal-template has neither .synced-paths.txt nor "
            "_core/.tooling/template/paths.base.txt") in problems


def test_check_reports_a_template_the_manifest_does_not_hold(tmp_path: Path) -> None:
    platform = _platform(tmp_path)
    _checkout(platform, "tools/derived", {})

    problems = check.check_build(_manifest("nowhere"), platform)

    assert "template unusable for tools/derived: nowhere is not a repository in the manifest" in problems
    assert check.drift_lines(_manifest("nowhere"), platform) == []


def test_drift_does_not_change_the_exit_status(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    manifest_dir = tmp_path / "manifest"
    root = tmp_path / "root"
    home = tmp_path / "home"
    home.mkdir()
    platform = Platform(root=root, home=home)
    _write(manifest_dir, {
        "layout.toml": 'version = 1\nfolders = []\nroles = []\nenvs = "envs"\n',
        "repos.toml": '[[repo]]\nname = "agent-template"\nurl = ""\npath = "tools/agent-template"\nbranch = "develop"\n\n'
                      '[[repo]]\nname = "derived"\nurl = ""\npath = "tools/derived"\nbranch = "develop"\n'
                      'template = "agent-template"\n',
    })
    _agent_template(platform)
    _checkout(platform, "tools/derived", {})
    _write(root / "state/platform/staged", {"links.json": "[]"})

    status = cli.main(["--root", str(root), "--home", str(home), "--manifest", str(manifest_dir), "check"])

    printed = capsys.readouterr().out
    assert "template drift: tools/derived from agent-template: 3 missing, 0 differ, 0 same" in printed
    assert printed.endswith("check: clean\n")
    assert status == 0


def test_a_path_list_ships_its_plain_lines_only() -> None:
    assert template_lists.base_entries(PATH_LIST) == ["Taskfile.yml", ".tooling/check.sh", "docs/guide.md"]


def test_a_repository_list_names_its_own_files() -> None:
    text = "# header\n!Taskfile.yml  # why\n\n!docs/a.md\n"

    assert template_lists.declared_own(text) == ["Taskfile.yml", "docs/a.md"]
