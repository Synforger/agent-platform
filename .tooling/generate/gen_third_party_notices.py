#!/usr/bin/env python3
"""Write `THIRD_PARTY_NOTICES.md` from the dependency tree. Run by `task gen-notices`.

The lock files at the repository root and in `frontend/` choose the tool of each language:

- `uv.lock`         pip-licenses in a throwaway uv environment (run-time dependencies)
- `pnpm-lock.yaml`  `pnpm licenses list` in a throwaway install of the lock (production dependencies)

With a `uv.lock`, only run-time dependencies are counted, and the lock says which: the rows are the packages
that `uv export --locked` names without uv's default groups (`dev` and any other) and without the project
itself. Their licenses are read in a throwaway environment, so the repository's own environment is neither
read nor changed, and pip-licenses is told where to read a license (`--from=meta`, the license a package
declares in its metadata), because its default changed between releases (5 printed the metadata or else the
classifier, 6 prints both) and a table written by one release differed from the next one's.
A lock that is behind `pyproject.toml` stops the run.

A package's link is the URL pip-licenses prints. Where that is empty or `UNKNOWN` (pip-licenses 6 takes only the
well-known `Project-URL` labels, so a package that labels its only URL `github` gets none), the link is one of
the package's `Project-URL` entries in the same environment: the label `Homepage`, else `Source`, else
`Repository` (case ignored), else the first entry. A package with none has an empty cell. The entries are read by
running this file with `--project-urls` in that environment, which prints them as JSON.

With a `pnpm-lock.yaml`, the same holds for Node: pnpm reads a license from the installed copy of the package
and prints `Unknown` for all of them where there is no `node_modules` (a new worktree). So the lock is installed
in a throwaway folder, and the repository's own `node_modules` is neither read nor changed.

Without a lock, Python reads the active environment's installed packages (pip-licenses, with the same
`--from=meta`) where one of those two folders declares Python dependencies (`pyproject.toml`,
`requirements*.txt`, `setup.py` or `setup.cfg`), and Node reads `license-checker-rseidelsohn` where a `package.json` is. A language that nothing declares is
not listed, and nothing is installed for it. A tool a lock names that is missing or fails stops
the run, and nothing is written. Running it twice on an unchanged environment gives an identical file.

Where the locks' tools answer that there is no run-time dependency, one sentence saying so stands where the
table would. With no lock, with a declared language that no tool could list, or with a lock that names
dependencies of which none is installed, an empty list proves nothing: the file is left as it is and the run
fails.

A repository may add `.tooling/repo/notice-notes.txt` for what those tools cannot list, such as a C library
bundled inside a wheel: one `<package> | <note>` per line (blank lines and lines starting with `#` are
skipped). The note follows the package's license in parentheses. A package named there that is not a
dependency is reported on stderr; a line of another shape stops the run, and nothing is written.

A notices file with sections written by hand marks where the table goes with one pair of lines holding only
`<!-- generated:start -->` and `<!-- generated:end -->`. Then only the table (its header row to its last row,
without the title and the paragraph above it) is written between them, and every byte outside them and both
marker lines stay. A file with neither marker, or no file, is written whole. A marker without its partner, a
second pair or an end before its start stops the run with the file and line, and nothing is written.
"""

from __future__ import annotations

import importlib.metadata
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
OUTPUT = REPO_ROOT / "THIRD_PARTY_NOTICES.md"
LOCK_FOLDERS = (REPO_ROOT, REPO_ROOT / "frontend")
# Besides `uv.lock`: without one of these, the active environment holds no dependency of the repository.
PYTHON_DECLARATIONS = ("pyproject.toml", "requirements*.txt", "setup.py", "setup.cfg")
NOTES = REPO_ROOT / ".tooling" / "repo" / "notice-notes.txt"
MARKS = (b"<!-- generated:start -->", b"<!-- generated:end -->")
NO_DEPENDENCIES = "This project has no run-time dependencies.\n"
# What pnpm prints instead of JSON when there is no production dependency (newer releases print `{}`).
PNPM_NO_PACKAGES = "No licenses in packages found"
# What the lock counts. CycloneDX names every package, while the requirements format gives a local path
# dependency as its path alone. `--locked` neither rewrites the lock nor reads one that is behind.
UV_EXPORT = (
    "uv", "export", "--locked", "--no-default-groups", "--no-emit-project", "--format", "cyclonedx1.5",
)
# Where the licenses are read: a fresh environment without any default dependency group. `--with-system`,
# because pip-licenses otherwise hides itself and its own dependencies, even where the repository uses them.
UV_ENVIRONMENT = ("uv", "run", "--isolated", "--no-default-groups", "--with", "pip-licenses")
# `--from=meta` is the license a package declares in its metadata. The default of pip-licenses 6 (`mixed`) prints
# that and the Trove classifier together (`MIT; MIT License`, in an order that differs between 6.0 releases), and
# the default of 5 printed one of them, so an unchanged environment gave a different table on each release.
PIP_LICENSES_OPTIONS = ("--from=meta", "--format", "json", "--with-urls")
UV_PIP_LICENSES = (*UV_ENVIRONMENT, "pip-licenses", "--with-system", *PIP_LICENSES_OPTIONS)
# The same environment, asked for the `Project-URL` entries that pip-licenses does not read.
PROJECT_URLS_FLAG = "--project-urls"
UV_PROJECT_URLS = (*UV_ENVIRONMENT, "python", str(Path(__file__).resolve()), PROJECT_URLS_FLAG)
# The labels of `Project-URL` that name a package's home, in the order they are preferred (compared in lower case).
PROJECT_URL_LABELS = ("homepage", "source", "repository")
# What pip-licenses prints where it has no URL to give.
NO_URL = ("", "UNKNOWN")
# Where the Node licenses are read: the lock installed in a throwaway folder, without scripts (no license needs
# one). Besides the lock, pnpm reads the manifest and the settings beside it.
PNPM_INSTALL = ("pnpm", "install", "--frozen-lockfile", "--prod", "--ignore-scripts")
PNPM_LICENSES = ("pnpm", "licenses", "list", "--prod", "--json")
PNPM_INPUTS = ("package.json", "pnpm-lock.yaml", ".npmrc", "pnpm-workspace.yaml")


class CollectionError(Exception):
    """A tool that a lock file names could not list the dependencies."""


class NotesError(Exception):
    """A line of the repository's notes file cannot be used."""


class MarksError(Exception):
    """The markers in the notices file do not form one pair."""


def have(name: str) -> bool:
    return shutil.which(name) is not None


def run(cmd: list[str], cwd: Path | None = None) -> str:
    try:
        out = subprocess.run(
            cmd, cwd=cwd, check=True, capture_output=True, text=True
        )
        return out.stdout
    except subprocess.CalledProcessError as exc:
        print(f"warning: {' '.join(cmd)} exited {exc.returncode}", file=sys.stderr)
        print(exc.stderr, file=sys.stderr)
        return ""
    except FileNotFoundError:
        return ""


def locked_folders(lock_name: str) -> list[Path]:
    """The folders that hold the lock file."""
    return [folder for folder in LOCK_FOLDERS if (folder / lock_name).is_file()]


def declares_python() -> bool:
    """Whether a file declares Python dependencies where lock files are looked for."""
    return any(any(folder.glob(pattern)) for folder in LOCK_FOLDERS for pattern in PYTHON_DECLARATIONS)


def run_locked(cmd: list[str], cwd: Path) -> str:
    """The output of a command a lock file chose; raise `CollectionError` when it cannot run or fails."""
    try:
        return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout
    except FileNotFoundError as error:
        raise CollectionError(f"{cmd[0]} is not installed, and a lock file in {cwd} needs it") from error
    except subprocess.CalledProcessError as error:
        raise CollectionError(f"{' '.join(cmd)} failed in {cwd}:\n{error.stderr}") from error


def pnpm_licenses(folder: Path) -> str:
    """The output of `pnpm licenses list` for the lock in a folder, read from a throwaway install of it."""
    with tempfile.TemporaryDirectory(prefix="notices-") as throwaway:
        for name in PNPM_INPUTS:
            if (folder / name).is_file():
                shutil.copy2(folder / name, throwaway)
        run_locked(list(PNPM_INSTALL), Path(throwaway))
        return run_locked(list(PNPM_LICENSES), Path(throwaway))


def is_link(source: str) -> bool:
    """Whether a source cell holds a URL that is shown as a link."""
    return source.startswith("http")


def pick_project_url(entries: Iterable[str]) -> str:
    """The link among `Project-URL` entries (`<label>, <url>`): label `Homepage`, `Source`, `Repository`, else first."""
    links = []
    for entry in entries:
        label, _, url = entry.partition(",")
        if is_link(url.strip()):
            links.append((label.strip().lower(), url.strip()))
    for wanted in PROJECT_URL_LABELS:
        for label, url in links:
            if label == wanted:
                return url
    return links[0][1] if links else ""


def environment_project_urls() -> dict[str, str]:
    """The link of each package installed in this Python's environment that has one, by its normalized name."""
    urls: dict[str, str] = {}
    for distribution in importlib.metadata.distributions():
        name = distribution.metadata["Name"]
        url = pick_project_url(distribution.metadata.get_all("Project-URL") or [])
        if name and url:
            urls.setdefault(normalized(name), url)
    return urls


def parsed_project_urls(raw: str) -> dict[str, str]:
    """The answer of `--project-urls`; no link for an empty answer, which a command that failed leaves."""
    return json.loads(raw) if raw.strip() else {}


def pip_licenses_rows(raw: str, project_urls: dict[str, str]) -> list[dict[str, str]]:
    """The rows of pip-licenses' JSON output; a package it gives no URL takes the one in `project_urls`, or none."""
    return [
        {
            "package": entry.get("Name", ""),
            "version": entry.get("Version", ""),
            "license": entry.get("License", ""),
            "source": entry["URL"]
            if entry.get("URL", "") not in NO_URL
            else project_urls.get(normalized(entry.get("Name", "")), ""),
            "lang": "python",
        }
        for entry in json.loads(raw)
        if entry.get("Name")
    ]


def pnpm_rows(raw: str) -> list[dict[str, str]] | None:
    """The rows of `pnpm licenses list --json`, packages grouped under their license; none for another answer."""
    if raw.strip() == PNPM_NO_PACKAGES:
        return []
    if not raw.lstrip().startswith("{"):
        return None
    return [
        {
            "package": entry.get("name", ""),
            "version": version,
            "license": license_name,
            "source": entry.get("homepage", ""),
            "lang": "node",
        }
        for license_name, entries in json.loads(raw).items()
        for entry in entries
        for version in entry.get("versions") or [entry.get("version", "")]
    ]


def normalized(package: str) -> str:
    """The form in which two spellings of one Python package name are equal (PEP 503)."""
    return re.sub(r"[-_.]+", "-", package).lower()


def exported_versions(raw: str) -> dict[str, set[str]]:
    """The locked versions of each package in `uv export`'s CycloneDX output; none for one without a version."""
    packages: dict[str, set[str]] = {}
    for component in json.loads(raw).get("components", []):
        versions = packages.setdefault(normalized(component["name"]), set())
        if component.get("version"):
            versions.add(component["version"])
    return packages


def only_exported(rows: list[dict[str, str]], exported: dict[str, set[str]]) -> list[dict[str, str]]:
    """One row for each installed version of an exported package.

    pip-licenses also sees the environment it runs in, which can hold another version of a package: where a
    locked version is among a package's rows, only the locked ones stay. Where none is (no version in the
    export, or one spelled differently), every row of the package stays, so that none is lost.
    """
    found: dict[str, dict[str, dict[str, str]]] = {}
    for row in rows:
        name = normalized(row["package"])
        if name in exported:
            found.setdefault(name, {})[row["version"]] = row
    return [
        row
        for name, by_version in found.items()
        for version, row in by_version.items()
        if version in exported[name] or not exported[name] & by_version.keys()
    ]


def joined(answers: list[list[dict[str, str]] | None]) -> list[dict[str, str]] | None:
    """The rows of every folder's answer; none when there is no row and a folder gave no answer."""
    rows = [row for answer in answers for row in answer or []]
    return rows if rows or None not in answers else None


def uv_rows(folder: Path) -> list[dict[str, str]] | None:
    """The run-time dependencies of the uv project in a folder; none when it names some and none is listed."""
    exported = exported_versions(run_locked(list(UV_EXPORT), folder))
    if not exported:
        return []
    project_urls = parsed_project_urls(run_locked(list(UV_PROJECT_URLS), folder))
    rows = pip_licenses_rows(run_locked(list(UV_PIP_LICENSES), folder), project_urls)
    return only_exported(rows, exported) or None


def python_deps() -> list[dict[str, str]] | None:
    """Collect Python deps via pip-licenses (= JSON output).

    Empty where a uv lock names none or nothing declares Python; none where no tool said what there is.
    """
    uv_folders = locked_folders("uv.lock")
    if uv_folders:
        return joined([uv_rows(folder) for folder in uv_folders])
    if not declares_python():
        return []
    if not have("pip-licenses"):
        if have("pip"):
            print("info: installing pip-licenses into the active env", file=sys.stderr)
            subprocess.run(
                [sys.executable, "-m", "pip", "install", "--quiet", "pip-licenses"],
                check=False,
            )
        if not have("pip-licenses"):
            return None
    raw = run(["pip-licenses", *PIP_LICENSES_OPTIONS])
    if not raw:
        return None
    try:
        project_urls = parsed_project_urls(run([sys.executable, str(Path(__file__).resolve()), PROJECT_URLS_FLAG]))
        return pip_licenses_rows(raw, project_urls) or None
    except json.JSONDecodeError:
        return None


def node_deps() -> list[dict[str, str]] | None:
    """Collect Node deps via pnpm, or license-checker-rseidelsohn without a pnpm lock.

    Empty where pnpm names none or no `package.json` is; none where no tool said what there is.
    """
    pnpm_folders = locked_folders("pnpm-lock.yaml")
    if pnpm_folders:
        return joined([pnpm_rows(pnpm_licenses(folder)) for folder in pnpm_folders])
    if not any((folder / "package.json").is_file() for folder in LOCK_FOLDERS):
        return []
    # An installed checker is used as is; otherwise npx runs it from its own cache, so
    # nothing is installed machine-wide.
    if have("license-checker-rseidelsohn"):
        checker = ["license-checker-rseidelsohn"]
    elif have("npx"):
        checker = ["npx", "--yes", "license-checker-rseidelsohn"]
    else:
        return None

    # Search candidate roots for a node project.
    for candidate in LOCK_FOLDERS:
        if (candidate / "package.json").is_file():
            raw = run([*checker, "--json", "--production"], cwd=candidate)
            if not raw:
                continue
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            out: list[dict[str, str]] = []
            for key, entry in data.items():
                name, _, version = key.rpartition("@")
                out.append({
                    "package": name or key,
                    "version": version,
                    "license": entry.get("licenses", ""),
                    "source": entry.get("repository", ""),
                    "lang": "node",
                })
            return out or None
    return None



def load_notes(path: Path) -> dict[str, str]:
    """The note of each package in the notes file; none when there is no file."""
    if not path.is_file():
        return {}
    notes: dict[str, str] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        package, _, note = (part.strip() for part in line.partition("|"))
        # A second `|` would add a column to the table; a second line would replace the first note unseen.
        if not package or not note or "|" in note or package in notes:
            where = f"{path.relative_to(REPO_ROOT)}:{number}"
            raise NotesError(f"{where}: expected one `<package> | <note>` line per package, got: {line}")
        notes[package] = note
    return notes


def with_notes(rows: list[dict[str, str]], notes: dict[str, str]) -> list[dict[str, str]]:
    """The rows with each noted package's license followed by its note in parentheses."""
    return [
        {**row, "license": f"{row['license'] or 'UNKNOWN'} ({notes[row['package']]})"}
        if row["package"] in notes
        else row
        for row in rows
    ]


def find_marks(lines: list[bytes]) -> tuple[int, int] | None:
    """The indexes of the start and end marker lines; none when no line is a marker."""
    found = [(index, line.strip()) for index, line in enumerate(lines) if line.strip() in MARKS]
    if not found:
        return None
    for position, (index, mark) in enumerate(found):
        if position >= len(MARKS) or mark != MARKS[position]:
            break
    else:
        if len(found) == len(MARKS):
            return found[0][0], found[1][0]
    where = f"{OUTPUT.relative_to(REPO_ROOT)}:{index + 1}"
    start, end = (mark.decode() for mark in MARKS)
    raise MarksError(f"{where}: expected one `{start}` line followed by one `{end}` line, or neither")


def render_table(rows: Iterable[dict[str, str]]) -> str:
    """The table of the rows, or the sentence that there is none."""
    rows = sorted(rows, key=lambda r: (r["lang"], r["package"].lower(), r["version"]))
    if not rows:
        return NO_DEPENDENCIES
    lines = [
        "| lang | package | version | license | source |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        src = r["source"] or ""
        if is_link(src):
            src = f"[link]({src})"
        lines.append(
            f"| {r['lang']} | {r['package']} | {r['version']} | "
            f"{r['license'] or 'UNKNOWN'} | {src} |"
        )
    lines.append("")
    return "\n".join(lines)


def render(rows: Iterable[dict[str, str]]) -> str:
    """The whole notices file."""
    lines = [
        "# Third-Party Notices",
        "",
        "This file is **auto-generated** by `task gen-notices` (=",
        f"`{Path(__file__).resolve().relative_to(REPO_ROOT)}`). Do not edit by hand;",
        "re-run the generator and commit the diff.",
        "",
        "",
    ]
    return "\n".join(lines) + render_table(rows)


def between_marks(lines: list[bytes], marks: tuple[int, int], table: str) -> bytes:
    """The file with what is between the markers replaced by the table, in the start marker's line ending."""
    start, end = marks
    newline = lines[start][len(lines[start].rstrip(b"\r\n")):]
    return b"".join([*lines[: start + 1], table.encode("utf-8").replace(b"\n", newline), *lines[end:]])


def main() -> int:
    try:
        notes = load_notes(NOTES)
        old_lines = OUTPUT.read_bytes().splitlines(keepends=True) if OUTPUT.is_file() else []
        marks = find_marks(old_lines)
        python_rows = python_deps()
        node_rows = node_deps()
    except (CollectionError, NotesError, MarksError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    rows = [*(python_rows or []), *(node_rows or [])]
    # Only a lock proves that there is none: without one, an empty list can mean that nothing is installed.
    locked = locked_folders("uv.lock") or locked_folders("pnpm-lock.yaml")
    none_to_list = bool(locked) and python_rows is not None and node_rows is not None
    if not rows and not none_to_list:
        print(
            f"warning: no deps collected, {OUTPUT.name} is left as it is (= no Python / Node dependency\n"
            "declared or installed). Run after `task setup` so pip-licenses / npm see installed deps.",
            file=sys.stderr,
        )
        return 1
    for package in sorted(notes.keys() - {row["package"] for row in rows}):
        print(f"warning: {NOTES.relative_to(REPO_ROOT)} names {package}, which is not a dependency", file=sys.stderr)
    noted = with_notes(rows, notes)
    if marks:
        OUTPUT.write_bytes(between_marks(old_lines, marks, render_table(noted)))
    else:
        OUTPUT.write_text(render(noted), encoding="utf-8")
    print(f"wrote {OUTPUT.relative_to(REPO_ROOT)} ({len(rows)} entries)")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == [PROJECT_URLS_FLAG]:
        print(json.dumps(environment_project_urls()))
        sys.exit(0)
    sys.exit(main())
