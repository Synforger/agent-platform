"""The `platform` command: read the arguments and call build or check.

Called by bin/platform. Exit status 0 when the step finished clean, 1 when it found or hit a problem.
"""
import argparse
import os
import sys
from pathlib import Path

from agent_platform import build as build_step
from agent_platform import check as check_step
from agent_platform.manifest import load
from agent_platform.platform import Platform

MANIFEST_DIR = Path(__file__).resolve().parents[2]
DEFAULT_ROOT = "~/agent-platform"
PERSONAL_DIR = "config/platform"


def main(argv: list[str] | None = None) -> int:
    """Run one subcommand and return its exit status."""
    parser = argparse.ArgumentParser(prog="platform", description="Build and check an agent platform.")
    parser.add_argument("--root", help=f"platform root (default: $AGENT_PLATFORM_ROOT or {DEFAULT_ROOT})")
    parser.add_argument("--home", help="the home whose entry points lead into the platform (default: ~)")
    parser.add_argument("--manifest", help="folder holding layout.toml, repos.toml and services.toml")
    commands = parser.add_subparsers(dest="command", required=True)
    build_parser = commands.add_parser("build", help="create folders, clone, build environments, stage entry points")
    build_parser.add_argument("--no-envs", action="store_true", help="skip building the tools' environments")
    commands.add_parser("check", help="list what is missing or wrong in a built platform")
    args = parser.parse_args(argv)

    home = Path(args.home).expanduser() if args.home else Path.home()
    root = Path(args.root or os.environ.get("AGENT_PLATFORM_ROOT") or DEFAULT_ROOT.replace("~", str(home))).expanduser()
    platform = Platform(root=root.resolve(), home=home.resolve())
    manifest = load(Path(args.manifest).expanduser() if args.manifest else MANIFEST_DIR, platform.root / PERSONAL_DIR)

    if args.command == "build":
        try:
            for line in build_step.build(manifest, platform, envs=not args.no_envs):
                print(line)
        except build_step.BuildError as error:
            print(f"build failed: {error}", file=sys.stderr)
            return 1
        return 0
    problems = check_step.check_build(manifest, platform)
    for problem in problems:
        print(problem)
    print("check: clean" if not problems else f"check: {len(problems)} problem(s)")
    return 0 if not problems else 1
