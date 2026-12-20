"""A manifest key this code has no field for: load leaves it out and names it, update goes on, check says it."""
from pathlib import Path

from agent_platform.check import check
from agent_platform.core import manifest
from agent_platform.core.platform import Platform
from agent_platform.update import update

LAYOUT = 'folders = []\nroles = []\nenvs = "envs"\n'
REPO = '[[repo]]\nname = "tool"\nurl = "u"\npath = "tools/tool"\nbranch = "main"\n'


def _dir(tmp_path: Path, repos: str) -> Path:
    (tmp_path / "layout.toml").write_text(LAYOUT)
    (tmp_path / "repos.toml").write_text(repos)
    return tmp_path


def test_load_reads_a_repo_with_a_key_it_does_not_know_and_names_the_key(tmp_path: Path) -> None:
    loaded = manifest.load(_dir(tmp_path, REPO + 'verify_later = ["x"]\n'), tmp_path / "absent")
    assert [repo.name for repo in loaded.repos] == ["tool"]
    assert loaded.unknown_keys == ("repo tool: verify_later",)


def test_load_names_an_unknown_key_of_a_service_and_of_a_link(tmp_path: Path) -> None:
    (tmp_path / "layout.toml").write_text(LAYOUT + '[[link]]\nat = "a"\nto = "b"\nmode = "x"\n')
    (tmp_path / "services.toml").write_text('[[service]]\nlabel = "s"\ntool = "t"\nworking_directory = "w"\n'
                                            'program = ["p"]\nlogs = "l"\nkeep_alive = true\nnew_key = 1\n')
    loaded = manifest.load(tmp_path, tmp_path / "absent")
    assert loaded.unknown_keys == ("link a: mode", "service s: new_key")


def test_a_manifest_of_known_keys_has_no_unknown_key(tmp_path: Path) -> None:
    loaded = manifest.load(_dir(tmp_path, REPO + 'verify_full = [["x"]]\n'), tmp_path / "absent")
    assert loaded.unknown_keys == () and loaded.repos[0].verify_full == (("x",),)


def test_update_goes_on_and_says_the_keys_the_next_run_reads(tmp_path: Path) -> None:
    platform = Platform(root=tmp_path / "root", home=tmp_path / "home")
    declared = manifest.load(_dir(tmp_path, REPO + 'verify_later = ["x"]\n'), tmp_path / "absent")
    lines, failures = update.update(declared, platform, reload_manifest=lambda: declared)
    assert failures == 0
    assert ("note    manifest: keys this code does not know yet: repo tool: verify_later; the next run reads them"
            in lines)


def test_check_makes_an_unknown_key_a_problem_line(tmp_path: Path) -> None:
    platform = Platform(root=tmp_path / "root", home=tmp_path / "home")
    declared = manifest.load(_dir(tmp_path, REPO + 'verify_later = ["x"]\n'), tmp_path / "absent")
    assert "manifest key this code does not know: repo tool: verify_later" in check.check_build(declared, platform)
