"""What the manifest reads of the load line and what `platform check` says of its shape."""
import shutil
import tomllib
from pathlib import Path

import pytest

from agent_platform.check import check
from agent_platform.check._internal import load_line
from agent_platform.core import manifest
from agent_platform.core.platform import Platform

PRODUCT = Path(__file__).resolve().parents[2] / "load-line.toml"


@pytest.fixture()
def manifest_dirs(tmp_path: Path) -> tuple[Path, Path]:
    """A manifest folder with the product's layout and load line, and an empty folder for the machine's own files."""
    manifest_dir, personal_dir = tmp_path / "manifest", tmp_path / "config/platform"
    manifest_dir.mkdir()
    personal_dir.mkdir(parents=True)
    (manifest_dir / "layout.toml").write_text('folders = []\nroles = []\nenvs = "envs"\n')
    shutil.copy(PRODUCT, manifest_dir / "load-line.toml")
    return manifest_dir, personal_dir


def _product() -> dict[str, dict]:
    """The load line this repository ships, as read."""
    with PRODUCT.open("rb") as handle:
        return tomllib.load(handle)


def _with(table: str, key: str, value: object) -> dict[str, dict]:
    """The product's load line with one key set to another value."""
    tables = _product()
    tables[table] = {**tables[table], key: value}
    return tables


def test_the_shipped_load_line_has_every_key_of_the_right_kind(manifest_dirs: tuple[Path, Path]) -> None:
    loaded = manifest.load(*manifest_dirs)
    assert loaded.load_line == _product()
    assert set(loaded.load_line) == set(load_line.SHAPE)
    assert load_line.problems(loaded.load_line) == []


def test_without_either_file_there_is_nothing_to_say(tmp_path: Path) -> None:
    (tmp_path / "layout.toml").write_text('folders = []\nroles = []\nenvs = "envs"\n')
    loaded = manifest.load(tmp_path, tmp_path / "absent")
    assert loaded.load_line == {}
    assert load_line.problems(loaded.load_line) == []


def test_the_machine_s_file_changes_single_keys_and_keeps_the_rest(manifest_dirs: tuple[Path, Path]) -> None:
    manifest_dir, personal_dir = manifest_dirs
    (personal_dir / "load-line.toml").write_text("[line]\ntab_ratio = 2.0\n\n[wake]\ninterval_minutes = 2\n")
    tables = manifest.load(manifest_dir, personal_dir).load_line
    product = _product()
    assert tables["line"] == {**product["line"], "tab_ratio": 2.0}
    assert tables["wake"] == {"interval_minutes": 2}
    assert tables["bundles"] == product["bundles"] and tables["hook"] == product["hook"]
    assert load_line.problems(tables) == []


def test_a_machine_s_value_is_checked_after_it_is_laid_over(manifest_dirs: tuple[Path, Path]) -> None:
    manifest_dir, personal_dir = manifest_dirs
    (personal_dir / "load-line.toml").write_text("[line]\ntab_exit_ratio = 0.75\n")
    tables = manifest.load(manifest_dir, personal_dir).load_line
    assert load_line.problems(tables) == [
        "load line: [line] tab_exit_ratio 0.75 is not below tab_ratio 0.75 (the state would not settle between the two lines)"]


def test_check_names_the_load_line_s_problems_with_the_rest(manifest_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    manifest_dir, personal_dir = manifest_dirs
    (personal_dir / "load-line.toml").write_text("[line]\npressure_stop = 2.0\n")
    loaded = manifest.load(manifest_dir, personal_dir)
    problems = check.check_build(loaded, Platform(root=tmp_path / "root", home=tmp_path / "home"))
    assert "load line: [line] pressure_stop is a float (2.0), want a whole number" in problems


@pytest.mark.parametrize(("table", "key"), [(table, key) for table, keys in load_line.SHAPE.items() for key in keys])
def test_a_missing_key_is_named(table: str, key: str) -> None:
    tables = _product()
    tables[table] = {name: value for name, value in tables[table].items() if name != key}
    assert load_line.problems(tables) == [f"load line: [{table}] {key} missing"]


def test_a_missing_table_is_named_once() -> None:
    tables = {name: value for name, value in _product().items() if name != "hook"}
    assert load_line.problems(tables) == ["load line: [hook] missing"]


@pytest.mark.parametrize(("table", "key", "value", "line"), [
    ("line", "tab_ratio", "1.5", "load line: [line] tab_ratio is a string ('1.5'), want a number"),
    ("line", "tab_ratio", True, "load line: [line] tab_ratio is a boolean, want a number"),
    ("line", "pressure_stop", 4.0, "load line: [line] pressure_stop is a float (4.0), want a whole number"),
    ("bundles", "age_minutes", 10.5, "load line: [bundles] age_minutes is a float (10.5), want a whole number"),
    ("hook", "stale_minutes", [3], "load line: [hook] stale_minutes is an array, want a whole number"),
    ("wake", "interval_minutes", {"minutes": 1}, "load line: [wake] interval_minutes is a table, want a whole number"),
])
def test_a_value_of_another_kind_is_named(table: str, key: str, value: object, line: str) -> None:
    assert line in load_line.problems(_with(table, key, value))


def test_an_integer_is_a_number_where_a_number_is_wanted() -> None:
    assert load_line.problems(_with("bundles", "cpu_percent", 50)) == []
    assert load_line.problems(_with("line", "tab_ratio", 2)) == []


def test_a_table_that_is_not_a_table_is_named() -> None:
    tables = {**_product(), "wake": 1}
    assert load_line.problems(tables) == ["load line: [wake] is an integer (1), want a table"]


@pytest.mark.parametrize(("tab_ratio", "tab_exit_ratio"), [(1.5, 1.5), (1.5, 1.6), (1, 1)])
def test_an_exit_line_not_below_the_entry_line_is_named(tab_ratio: float, tab_exit_ratio: float) -> None:
    tables = _product()
    tables["line"] = {**tables["line"], "tab_ratio": tab_ratio, "tab_exit_ratio": tab_exit_ratio}
    assert load_line.problems(tables) == [(f"load line: [line] tab_exit_ratio {tab_exit_ratio} is not below tab_ratio {tab_ratio} "
                                           f"(the state would not settle between the two lines)")]


@pytest.mark.parametrize("level", [1, 2, 4])
def test_each_pressure_macos_reports_is_a_stop_level(level: int) -> None:
    assert load_line.problems(_with("line", "pressure_stop", level)) == []


@pytest.mark.parametrize("level", [0, 3, 5, -1])
def test_a_pressure_macos_never_reports_is_named(level: int) -> None:
    assert load_line.problems(_with("line", "pressure_stop", level)) == [
        f"load line: [line] pressure_stop {level}, want 1, 2 or 4 (the levels macOS reports: normal, warn, critical)"]


@pytest.mark.parametrize(("table", "key", "value"), [("hook", "note_minutes", 0), ("line", "tab_ratio", -1.5)])
def test_a_value_not_above_zero_is_named(table: str, key: str, value: float) -> None:
    assert f"load line: [{table}] {key} {value}, want one above 0" in load_line.problems(_with(table, key, value))


def test_a_key_or_table_the_load_line_does_not_have_is_named() -> None:
    tables = {**_with("line", "rato", 2.0), "limits": {"cpu": 1}}
    assert load_line.problems(tables) == ["load line: [limits] is not a table of the load line",
                                          "load line: [line] rato is not a key of the load line"]


@pytest.mark.parametrize("tier", ["tiers/AP", "tiers/AP/tiers/guard", "projects/AP", "normal"])
def test_a_tier_folder_is_a_platform_tier(tier: str) -> None:
    assert load_line.problems(_with("notify", "platform_tier", tier)) == []


@pytest.mark.parametrize(("value", "kind"), [
    ("", "a string ('')"), ("/projects/AP", "a string ('/projects/AP')"), ("projects/AP/", "a string ('projects/AP/')"),
    ("projects/../AP", "a string ('projects/../AP')"), ("projects//AP", "a string ('projects//AP')"), (1, "an integer (1)"),
])
def test_a_platform_tier_that_is_not_a_tier_folder_is_named(value: object, kind: str) -> None:
    assert load_line.problems(_with("notify", "platform_tier", value)) == [
        f"load line: [notify] platform_tier is {kind}, want {load_line.TIER}"]
