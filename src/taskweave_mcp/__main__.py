"""Command-line entry point: taskweave --transport stdio|http."""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import os
import sys

from . import __version__, health, httpapp, redaction, settings
from .config import ENV_PROFILE, Config, ConfigError, jobs_dir_override, load_config
from .jobs import JobManager
from .server import create_server


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="taskweave",
        description="TaskWeave runs long tasks in the background using your own signed-in Claude Code.",
    )
    p.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    p.add_argument("--host", default="127.0.0.1", help="HTTP bind address (default: 127.0.0.1)")
    p.add_argument("--port", type=int, default=8080, help="HTTP port (default: 8080)")
    p.add_argument("--profile", help=f"settings profile to use (default: ${ENV_PROFILE}; none: environment only)")
    p.add_argument("--config", help="settings file (default: $TASKWEAVE_CONFIG or the per-user taskweave.toml)")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = p.add_subparsers(dest="command")
    doctor = commands.add_parser(
        "doctor",
        help="check the settings, CLIs, workspace and jobs folder without starting the server",
    )
    # SUPPRESS keeps a top-level --profile/--config from being overwritten by the subparser.
    doctor.add_argument("--profile", default=argparse.SUPPRESS,
                        help="settings profile to check (default: $TASKWEAVE_PROFILE)")
    doctor.add_argument("--config", default=argparse.SUPPRESS,
                        help="settings file to read profiles from")
    doctor.add_argument("--json", action="store_true", help="print the full report as JSON")
    return p


def run_doctor(args: argparse.Namespace) -> int:
    """Run the same health checks as the control center, for scripts and first-run setup."""
    profile = (getattr(args, "profile", None) or (os.environ.get(ENV_PROFILE) or "").strip() or None)
    try:
        if profile:
            path = settings.settings_path(os.environ, getattr(args, "config", None))
            env = settings.environment_for(path, profile, os.environ)
            values = settings.read_profiles(path)[profile]
            report = health.run_checks(
                env, kind="profile", jobs_dir=settings.jobs_dir_for(values)
            )
        else:
            try:
                jobs_dir = jobs_dir_override()
            except ConfigError:
                jobs_dir = None
            report = health.run_checks(os.environ, kind="environment", jobs_dir=jobs_dir)
    except settings.SettingsError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"Could not check this setup: {type(exc).__name__}", file=sys.stderr)
        return 2

    if getattr(args, "json", False):
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        for check in report["checks"]:
            print(f"[{check['status']}] {check['title']}: {check['summary']}")
            for detail in check["details"]:
                print(f"      {detail}")
            if check["hint"]:
                print(f"      -> {check['hint']}")
        print(f"\nOverall: {report['overall']}")
    return 0 if report["overall"] != health.FAIL else 1


def load(args: argparse.Namespace) -> Config:
    """Environment-only settings, or a settings profile with the environment on top."""
    profile = args.profile or (os.environ.get(ENV_PROFILE) or "").strip() or None
    if not profile:
        return load_config()
    path = settings.settings_path(os.environ, args.config)
    try:
        env = settings.environment_for(path, profile, os.environ)
    except settings.SettingsError as exc:
        raise ConfigError([str(exc)]) from None
    return dataclasses.replace(load_config(env), settings_path=path, profile=profile)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # stdout carries the MCP protocol in stdio mode, so all logging goes to stderr.
    secrets = redaction.secret_values()
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(redaction.RedactingFormatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s", secrets))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    if getattr(args, "command", None) == "doctor":
        return run_doctor(args)
    try:
        config = load(args)
    except ConfigError as exc:
        print(redaction.redact(str(exc), secrets), file=sys.stderr)
        return 2
    for warning in config.warnings:
        logging.getLogger("taskweave_mcp").warning(warning)

    if args.transport == "http":
        problems = httpapp.validate_http_settings(args.host, config.auth_token)
        if problems:
            print("Cannot start HTTP transport:\n" + "\n".join(f"  - {p}" for p in problems),
                  file=sys.stderr)
            return 2
        if not httpapp.is_loopback(args.host):
            logging.getLogger("taskweave_mcp").warning(
                "Listening on non-loopback host %s. Put TLS (a tunnel or reverse proxy) in front of it.",
                args.host)

    try:
        manager = JobManager(config)
    except OSError as exc:
        print(
            f"Cannot create or read the jobs directory {config.jobs_dir} "
            f"({exc.strerror or type(exc).__name__}). Make sure its parent is a folder you can "
            "write to, or set TASKWEAVE_JOBS_DIR to one.",
            file=sys.stderr,
        )
        return 2
    try:
        if args.transport == "http":
            server = create_server(
                manager, host=args.host, port=args.port,
                transport_security=httpapp.no_rebinding_protection(),
            )
            httpapp.serve(server, args.host, args.port, config.auth_token)
        else:
            create_server(manager).run(transport="stdio")
    finally:
        manager.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
