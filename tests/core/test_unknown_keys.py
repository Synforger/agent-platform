"""A manifest key this code has no field for: load leaves it out and names it, update goes on, check says it."""
from pathlib import Path

import pytest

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


def _one_service(tmp_path: Path, keys: str) -> manifest.ServiceEntry:
    """The one service of a manifest that declares it with these extra keys."""
    (tmp_path / "services.toml").write_text('[[service]]\nlabel = "s"\ntool = "t"\nworking_directory = "w"\n'
                                            f'program = ["p"]\nlogs = "l"\nkeep_alive = true\n{keys}')
    [service] = manifest.load(_dir(tmp_path, REPO), tmp_path / "absent").services
    return service


def test_a_service_reads_its_own_restart_paths_and_the_command_that_prepares_it(tmp_path: Path) -> None:
    service = _one_service(tmp_path, 'restart_on = ["engines/"]\nprepare = ["make", "engine"]\n')
    assert (service.restart_on, service.prepare) == (("engines/",), ("make", "engine"))


def test_a_service_that_is_prepared_but_names_no_paths_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="service s: prepare needs restart_on"):
        _one_service(tmp_path, 'prepare = ["make"]\n')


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
