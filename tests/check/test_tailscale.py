"""What check says about the openings Tailscale has: the ones declared nowhere, the declared ones that are closed,
and that it cannot tell when it cannot. Tailscale's answers are made up in the shape `serve status --json` gives."""
import dataclasses
import json
import re
import shlex
from pathlib import Path

import pytest

from agent_platform.check import check
from agent_platform.check._internal import tailscale_openings, tailscale_status
from agent_platform.core.manifest import Manifest, TailscaleOpening, load
from agent_platform.core.platform import Platform

HOST = "made-up.example.ts.net"
TOOL = "com.example.tool"
WEEKLY = "com.example.weekly"

STATUS = {
    "TCP": {"443": {"HTTPS": True}, "8443": {"HTTPS": True}},
    "Web": {
        f"{HOST}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8000"},
                                     "/more": {"Proxy": "http://localhost:8001/more"}}},
        f"{HOST}:8443": {"Handlers": {"/hook": {"Proxy": "http://127.0.0.1:8002/hook"}}},
    },
    "AllowFunnel": {f"{HOST}:8443": True},
}

DECLARED = f"""
[[service]]
label = "{TOOL}"
tool = "tool"
working_directory = "{{root}}/tools/tool"
program = ["true"]
logs = "{{root}}/state/tool/logs/serve"
keep_alive = true

[[service.tailscale]]
mode = "serve"
port = 443
target = "http://127.0.0.1:8000"

[[service.tailscale]]
mode = "serve"
port = 443
path = "/more"
target = "http://localhost:8001/more"

[[service]]
label = "{WEEKLY}"
tool = "plain"
working_directory = "{{home}}"
program = ["true"]
logs = "{{root}}/state/plain/weekly"
keep_alive = true

[[service.tailscale]]
mode = "funnel"
port = 8443
path = "/hook"
target = "http://127.0.0.1:8002/hook"
"""


def _manifest(made_up: tuple[Path, Platform], services: str = DECLARED) -> Manifest:
    """The made-up manifest with these services."""
    manifest_dir, platform = made_up
    (manifest_dir / "services.toml").write_text(services)
    return load(manifest_dir, platform.root / "config/platform")


def _fake(folder: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> Path:
    """Stand a shell script in for the command inside the macOS app."""
    command = folder / "fake-tailscale"
    command.write_text(f"#!/bin/sh\n{script}\n")
    command.chmod(0o755)
    monkeypatch.setattr(tailscale_status, "APP_COMMAND", command)
    return command


def _answers(folder: Path, monkeypatch: pytest.MonkeyPatch, status: object) -> Path:
    """A Tailscale that gives this answer to `serve status --json` and fails on anything else."""
    answer = shlex.quote(json.dumps(status))
    return _fake(folder, monkeypatch, f'[ "$*" = "serve status --json" ] || exit 64\nprintf %s {answer}')


def _stopped(manifest: Manifest, label: str) -> Manifest:
    """The manifest with one service declared stopped."""
    services = tuple(dataclasses.replace(service, stopped="waiting for the fix") if service.label == label else service
                     for service in manifest.services)
    return dataclasses.replace(manifest, services=services)


def test_a_declaration_is_read_with_the_root_path_when_none_is_given(made_up: tuple[Path, Platform]) -> None:
    tool, weekly = _manifest(made_up).services

    assert tool.tailscale == (TailscaleOpening("serve", 443, "http://127.0.0.1:8000", "/"),
                              TailscaleOpening("serve", 443, "http://localhost:8001/more", "/more"))
    assert weekly.tailscale == (TailscaleOpening("funnel", 8443, "http://127.0.0.1:8002/hook", "/hook"),)


@pytest.mark.parametrize(("line", "changed", "refusal"), [
    ('mode = "funnel"', 'mode = "public"', "tailscale mode 'public'"),
    ("port = 8443", 'port = "8443"', "tailscale port '8443'"),
    ("port = 8443", "port = 0", "tailscale port 0"),
    ('path = "/hook"', 'path = "hook"', "tailscale path 'hook'"),
    ('target = "http://127.0.0.1:8002/hook"', 'target = " "', "tailscale target is empty"),
])
def test_a_declaration_that_cannot_match_an_opening_is_refused(made_up: tuple[Path, Platform], line: str,
                                                               changed: str, refusal: str) -> None:
    with pytest.raises(ValueError, match=f"service {WEEKLY}: {refusal}"):
        _manifest(made_up, DECLARED.replace(line, changed))


def test_openings_as_declared_are_clean(made_up: tuple[Path, Platform], tmp_path: Path,
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    _answers(tmp_path, monkeypatch, STATUS)

    assert check._tailscale(_manifest(made_up)) == []


def test_an_opening_declared_nowhere_is_named(made_up: tuple[Path, Platform], tmp_path: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    _answers(tmp_path, monkeypatch, STATUS)
    manifest = _manifest(made_up, DECLARED.split(f'[[service]]\nlabel = "{WEEKLY}"')[0])

    assert check._tailscale(manifest) == [
        "tailscale opening not declared: funnel port 8443 path /hook -> http://127.0.0.1:8002/hook "
        "(add it as [[service.tailscale]] to the service that answers it, or as [[tailscale]] with a reason when no "
        "service here does, or close it)"]


@pytest.mark.parametrize(("line", "changed"), [
    ('mode = "funnel"', 'mode = "serve"'),
    ("port = 8443", "port = 10000"),
    ('path = "/hook"', 'path = "/other"'),
    ('target = "http://127.0.0.1:8002/hook"', 'target = "http://127.0.0.1:9/hook"'),
])
def test_an_opening_that_differs_in_any_field_is_both_undeclared_and_closed(
        made_up: tuple[Path, Platform], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str,
        changed: str) -> None:
    _answers(tmp_path, monkeypatch, STATUS)

    undeclared, closed = check._tailscale(_manifest(made_up, DECLARED.replace(line, changed)))

    assert undeclared.startswith("tailscale opening not declared: funnel port 8443 path /hook -> ")
    assert closed.startswith(f"tailscale opening declared but not open: {WEEKLY}: ")


def test_a_declared_opening_that_is_closed_is_named(made_up: tuple[Path, Platform], tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    _answers(tmp_path, monkeypatch, {})

    assert check._tailscale(_manifest(made_up)) == [
        f"tailscale opening declared but not open: {TOOL}: serve port 443 path / -> http://127.0.0.1:8000",
        f"tailscale opening declared but not open: {TOOL}: serve port 443 path /more -> http://localhost:8001/more",
        f"tailscale opening declared but not open: {WEEKLY}: funnel port 8443 path /hook -> "
        "http://127.0.0.1:8002/hook"]


def test_the_closed_openings_of_a_stopped_service_are_not_counted_and_the_stop_gives_the_reason(
        made_up: tuple[Path, Platform], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _answers(tmp_path, monkeypatch, {})
    manifest = _stopped(_manifest(made_up), TOOL)

    [problem] = check._tailscale(manifest)

    assert problem.startswith(f"tailscale opening declared but not open: {WEEKLY}: ")
    assert f"service stopped on purpose: {TOOL} (waiting for the fix; do not load it)" in check.update_notes(
        manifest, made_up[1])


def test_an_opening_a_stopped_service_declares_may_stay_open(made_up: tuple[Path, Platform], tmp_path: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    _answers(tmp_path, monkeypatch, STATUS)

    assert check._tailscale(_stopped(_manifest(made_up), WEEKLY)) == []


def test_a_funnel_running_in_a_terminal_is_an_opening() -> None:
    status = {"Foreground": {"session": {
        "TCP": {"443": {"HTTPS": True}},
        "Web": {f"{HOST}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8000"}}}},
        "AllowFunnel": {f"{HOST}:443": True}}}}

    assert tailscale_openings.opened(status) == {TailscaleOpening("funnel", 443, "http://127.0.0.1:8000")}


def test_forwarded_ports_and_paths_that_serve_something_themselves_are_openings() -> None:
    status = {
        "TCP": {"22": {"TCPForward": "127.0.0.1:22"},
                "853": {"TCPForward": "127.0.0.1:53", "TerminateTLS": HOST},
                "80": {"HTTP": True}},
        "Web": {f"{HOST}:80": {"Handlers": {"/files": {"Path": "/srv/files"}}}},
        "AllowFunnel": {f"{HOST}:853": True, f"{HOST}:22": False},
    }

    assert tailscale_openings.opened(status) == {
        TailscaleOpening("serve", 22, "tcp://127.0.0.1:22"),
        TailscaleOpening("funnel", 853, "tls-terminated-tcp://127.0.0.1:53"),
        TailscaleOpening("serve", 80, "path:/srv/files", "/files")}


@pytest.mark.parametrize(("status", "reason"), [
    ({"Services": {"svc:made-up": {}}}, "the status holds Services, which this check does not read"),
    ({"Foreground": {"session": {"Newer": {"a": 1}}}}, "the status holds Newer, which this check does not read"),
    ({"TCP": {"9": {"Newer": True}}}, "a port of a kind this check does not read (Newer)"),
    ([], "not in the shape this check reads"),
    ({"Web": {"no-port": {"Handlers": {}}}, "AllowFunnel": {"no-port": True}}, "not in the shape this check reads"),
])
def test_an_answer_that_could_hide_an_opening_is_not_clean(
        made_up: tuple[Path, Platform], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: object,
        reason: str) -> None:
    _answers(tmp_path, monkeypatch, status)

    [problem] = check._tailscale(_manifest(made_up, ""))

    assert problem.startswith("tailscale openings cannot be checked: ") and reason in problem


@pytest.mark.parametrize(("script", "reason"), [
    ("echo 'not running' >&2; echo 'start it' >&2; exit 1", "exited 1: not running start it"),
    ("echo 'not json'", "answered something that is not JSON"),
])
def test_a_command_that_cannot_be_read_is_named_even_with_nothing_declared(
        made_up: tuple[Path, Platform], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str,
        reason: str) -> None:
    command = _fake(tmp_path, monkeypatch, script)

    assert check._tailscale(_manifest(made_up, "")) == [
        f"tailscale openings cannot be checked: {command} serve status --json {reason}"]


def test_a_command_past_its_time_is_given_up(made_up: tuple[Path, Platform], tmp_path: Path,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tailscale_status, "STATUS_TIMEOUT_S", 0.5)
    _fake(tmp_path, monkeypatch, "exec sleep 5")

    [problem] = check._tailscale(_manifest(made_up))

    assert problem.endswith("did not answer in 0.5 s")


def test_declared_openings_without_a_command_cannot_be_checked(made_up: tuple[Path, Platform]) -> None:
    [problem] = check._tailscale(_manifest(made_up))

    assert problem.startswith("tailscale openings cannot be checked: no no-tailscale-in-tests on PATH and no ")


def test_a_machine_without_tailscale_and_without_declarations_says_nothing(made_up: tuple[Path, Platform]) -> None:
    assert check._tailscale(_manifest(made_up, "")) == []


OUTSIDE = """
[[tailscale]]
mode = "funnel"
port = 8443
path = "/hook"
target = "http://127.0.0.1:8002/hook"
reason = "a server set up by hand"
"""

# The two openings of the tool's service, with the third one declared outside the services instead.
WITH_OUTSIDE = DECLARED.split(f'[[service]]\nlabel = "{WEEKLY}"')[0] + OUTSIDE


def test_an_opening_outside_the_services_is_declared_and_its_reason_is_a_note(
        made_up: tuple[Path, Platform], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _answers(tmp_path, monkeypatch, STATUS)
    manifest = _manifest(made_up, WITH_OUTSIDE)

    assert check._tailscale(manifest) == []
    assert ("tailscale opening of no service: funnel port 8443 path /hook -> http://127.0.0.1:8002/hook "
            "(a server set up by hand)") in check.update_notes(manifest, made_up[1])


def test_a_machines_own_file_declares_openings_outside_the_services(made_up: tuple[Path, Platform]) -> None:
    (made_up[1].root / "config/platform/services.toml").write_text(OUTSIDE)

    manifest = _manifest(made_up, "")

    assert [(entry.opening.port, entry.reason) for entry in manifest.outside_openings] == [
        (8443, "a server set up by hand")]


def test_a_closed_opening_outside_the_services_is_named(made_up: tuple[Path, Platform], tmp_path: Path,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    _answers(tmp_path, monkeypatch, {})

    assert check._tailscale(_manifest(made_up, OUTSIDE)) == [
        "tailscale opening declared but not open: [[tailscale]]: funnel port 8443 path /hook -> "
        "http://127.0.0.1:8002/hook"]


@pytest.mark.parametrize(("line", "changed", "refusal"), [
    ('reason = "a server set up by hand"', "", "port 8443 path /hook: a reason is needed"),
    ('reason = "a server set up by hand"', 'reason = " "', "port 8443 path /hook: a reason is needed"),
    ('mode = "funnel"', 'mode = "public"', "mode 'public'"),
])
def test_an_opening_outside_the_services_without_a_reason_or_with_a_wrong_field_is_refused(
        made_up: tuple[Path, Platform], line: str, changed: str, refusal: str) -> None:
    with pytest.raises(ValueError, match=re.escape(f"[[tailscale]] {refusal}")):
        _manifest(made_up, OUTSIDE.replace(line, changed))


def test_a_reason_on_a_services_opening_is_refused(made_up: tuple[Path, Platform]) -> None:
    with pytest.raises(TypeError, match="reason"):
        _manifest(made_up, DECLARED.replace("port = 8443", 'port = 8443\nreason = "why"'))


def test_openings_outside_the_services_without_a_command_cannot_be_checked(made_up: tuple[Path, Platform]) -> None:
    [problem] = check._tailscale(_manifest(made_up, OUTSIDE))

    assert problem.startswith("tailscale openings cannot be checked: ")


def test_the_command_on_path_comes_before_the_apps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _fake(tmp_path, monkeypatch, "exit 0")
    assert tailscale_status.find_command() == str(app)
    on_path = tmp_path / "bin" / "tailscale"
    on_path.parent.mkdir()
    on_path.write_text("#!/bin/sh\n")
    on_path.chmod(0o755)
    monkeypatch.setattr(tailscale_status, "COMMAND_NAME", "tailscale")
    monkeypatch.setenv("PATH", str(on_path.parent))

    assert tailscale_status.find_command() == str(on_path)


def test_the_build_check_includes_the_openings(made_up: tuple[Path, Platform], tmp_path: Path,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    _answers(tmp_path, monkeypatch, STATUS)

    problems = check.check_build(_manifest(made_up, ""), made_up[1])

    assert sum(problem.startswith("tailscale opening not declared: ") for problem in problems) == 3
