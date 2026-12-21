"""The `platform` command: read the arguments and call build, check, cutover, rollback, update, records or memguard.

Called by bin/platform. Exit status 0 when the step finished clean, 1 when it found or hit a problem.
"""
import argparse
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from agent_platform._common import launchd
from agent_platform.build import build as build_step
from agent_platform.check import check as check_step
from agent_platform.cutover import cutover as cutover_step
from agent_platform.memguard import MemoryGuard
from agent_platform.update import timing_log, update as update_step
from agent_platform.records import sharing as sharing_step
from agent_platform.core.manifest import Manifest, load
from agent_platform.core.platform import Platform

MANIFEST_DIR = Path(__file__).resolve().parents[2]
DEFAULT_ROOT = "~/agent-platform"
PERSONAL_DIR = "config/platform"


def main(argv: list[str] | None = None, *, entered_s: float | None = None, import_s: float | None = None) -> int:
    """Run one subcommand and return its exit status. bin/platform gives `entered_s` (its first line's `time.time()`)
    and `import_s` (the seconds its import of this module took), which `update` writes in the timing log as `front`."""
    parser = argparse.ArgumentParser(prog="platform", description="Build and check an agent platform.")
    parser.add_argument("--root", help=f"platform root (default: $AGENT_PLATFORM_ROOT or {DEFAULT_ROOT})")
    parser.add_argument("--home", help="the home whose entry points lead into the platform (default: ~)")
    parser.add_argument("--manifest", help="folder holding layout.toml, repos.toml and services.toml")
    commands = parser.add_subparsers(dest="command", required=True)
    build_parser = commands.add_parser("build", help="create folders, clone, build environments, stage entry points")
    build_parser.add_argument("--no-envs", action="store_true", help="skip building the tools' environments")
    commands.add_parser("check", help="list what is missing or wrong in a built platform, and each repo's drift from its template")
    cutover_parser = commands.add_parser("cutover", help="switch this machine over to the built platform (resumes if stopped)")
    cutover_parser.add_argument("--plan", action="store_true", help="print the steps and exit")
    cutover_parser.add_argument("--allow-pid", type=int, action="append", default=[],
                                help="a Claude Code process that may keep running (the session driving the cutover)")
    commands.add_parser("rollback", help="undo every cutover step done so far, newest first, and take out the services "
                                         "installed since (resumes if stopped)")
    commands.add_parser("memguard", help="keep watching the memory and stop the newest heavy bundles while it runs short "
                                         "(what the com.synforger.memguard service runs)")
    commands.add_parser("update", help="bring each auto-updated checkout to its branch's head, with what the change needs")
    reload_parser = commands.add_parser("reload", help="reload services now, such as one whose program name changed, or "
                                                       "install one that is not installed (run it in front of the Mac)")
    reload_parser.add_argument("labels", nargs="+", help="the services' labels, as `platform check` names them")
    records_parser = commands.add_parser(
        "records", help="make two accounts' conversation records one folder, or take that back (run it outside every session)")
    records_parser.add_argument("direction", choices=("share", "unshare"))
    records_parser.add_argument("--plan", action="store_true", help="print what it would do and what stops it, and exit")
    args = parser.parse_args(argv)

    home = Path(args.home).expanduser() if args.home else Path.home()
    root = Path(args.root or os.environ.get("AGENT_PLATFORM_ROOT") or DEFAULT_ROOT.replace("~", str(home))).expanduser()
    loading_from = time.monotonic()
    platform = Platform(root=root.resolve(), home=home.resolve())
    manifest = load(Path(args.manifest).expanduser() if args.manifest else MANIFEST_DIR, platform.root / PERSONAL_DIR)
    load_s = time.monotonic() - loading_from

    if args.command == "build":
        try:
            for line in build_step.build(manifest, platform, envs=not args.no_envs):
                print(line)
        except build_step.BuildError as error:
            print(f"build failed: {error}", file=sys.stderr)
            return 1
        return 0
    if args.command == "memguard":
        MemoryGuard(platform.root).run()
        return 0
    launchctl = os.environ.get("PLATFORM_LAUNCHCTL", "launchctl")
    if args.command == "cutover":
        if args.plan:
            for step in cutover_step.plan(manifest, platform):
                print(f"{step.kind:16} {step.id}")
            return 0
        reasons = cutover_step.blockers(manifest, platform, allowed_pids=frozenset(args.allow_pid))
        if reasons:
            for reason in reasons:
                print(f"not starting: {reason}", file=sys.stderr)
            return 1
        return _report(lambda: cutover_step.cutover(manifest, platform, launchctl=launchctl), "cutover")
    if args.command == "rollback":
        return _report(lambda: cutover_step.rollback(manifest, platform, launchctl=launchctl), "rollback")
    if args.command == "records":
        return _records(args.direction, args.plan, manifest, platform, launchctl)
    if args.command in ("update", "reload"):
        if args.command == "update":
            front = None if entered_s is None or import_s is None else timing_log.FrontTime(
                process_s=timing_log.seconds_since_process_start(entered_s), import_s=import_s, load_s=load_s)
            started = time.monotonic()
            seconds: list[float] = []
            lines, failures = update_step.update(
                manifest, platform, launchctl=launchctl, gh=os.environ.get("PLATFORM_GH", "gh"),
                reload_manifest=lambda: load(Path(args.manifest).expanduser() if args.manifest else MANIFEST_DIR,
                                             platform.root / PERSONAL_DIR), seconds=seconds, front=front)
            lines = update_step.with_seconds(lines, seconds, time.monotonic() - started)
        else:
            lines, failures = update_step.reload_services(args.labels, manifest, platform, launchctl=launchctl)
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        for line in lines:
            print(f"{stamp} {line}")
        return 1 if failures else 0
    problems = check_step.check_build(manifest, platform, launchctl=launchctl)
    for problem in problems:
        print(problem)
    for line in check_step.drift_lines(manifest, platform) + check_step.update_notes(manifest, platform):
        print(line)
    print("check: clean" if not problems else f"check: {len(problems)} problem(s)")
    return 0 if not problems else 1


def _records(direction: str, is_plan: bool, manifest: Manifest, platform: Platform, launchctl: str) -> int:
    """Share the records or take that back, or print what that would do; return the exit status."""
    is_share = direction == "share"
    try:
        if is_plan:
            preview = (sharing_step.preview_share if is_share else sharing_step.preview_unshare)(manifest, platform)
            for line in preview.lines + [f"stops it: {reason}" for reason in preview.refusals]:
                print(line)
            return 1 if preview.refusals else 0
        if os.environ.get(sharing_step.CLIENT_TAB_ENV):
            print("not starting: this is a terminal of the client, which the change stops; "
                  "run it from a terminal application", file=sys.stderr)
            return 1
        print("checking, then changing with the client stopped: nothing more is printed until it ends, "
              "and Ctrl-C does not cut a change short", file=sys.stderr, flush=True)
        step = sharing_step.share if is_share else sharing_step.unshare
        for line in step(manifest, platform, launchctl=launchctl):
            print(line)
    except (sharing_step.SharingError, launchd.LaunchdError, subprocess.SubprocessError, OSError) as error:
        print(f"records {direction} stopped: {error}", file=sys.stderr)
        for problem in sharing_step.problems(platform):
            print(problem, file=sys.stderr)
        print("once that is settled, run it again; `platform check` names a change left half done", file=sys.stderr)
        return 1
    return 0


def _report(run, name: str) -> int:
    """Run a cutover or rollback, print its lines, and turn a failed step or a line saying `failed` into exit status 1."""
    try:
        lines = run()
    except cutover_step.CutoverError as error:
        print(f"{name} stopped: {error} (run it again to resume, or `platform rollback`)", file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    return 1 if any(line.startswith("failed ") for line in lines) else 0


if __name__ == "__main__":
    sys.exit(main())
