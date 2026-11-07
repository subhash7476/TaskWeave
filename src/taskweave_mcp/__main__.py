"""Command-line entry point: taskweave --transport stdio|http."""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import os
import shutil
import sys
import tempfile
from pathlib import Path

from . import __version__, health, httpapp, onboarding, redaction, settings
from .config import ENV_FOLDER_SETTINGS, ENV_PROFILE, Config, ConfigError, jobs_dir_override, load_config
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
    p.add_argument(
        "--setup-check", action="store_true",
        help="stdio only: check the whole configuration and serve over a temporary jobs folder that is "
             "deleted on exit, so a launcher can be proved without touching real job state",
    )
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
    doctor.add_argument("--support", action="store_true",
                        help="print a support report to paste into an issue (secrets, home-folder paths, user "
                             "name, e-mails and tunnel IDs removed)")
    run_test = commands.add_parser(
        "run-test",
        help="run the first-run test task (read-only, no tools, a few cents) and print a JSON result",
    )
    run_test.add_argument("--workspace", required=True, help="the folder the agent works in")
    run_test.add_argument("--jobs-dir", required=True, help="the jobs folder; the test uses a subfolder of it")
    run_test.add_argument("--claude-bin", help="path to the Claude CLI (default: found on PATH)")
    run_test.add_argument("--timeout", type=int, default=onboarding.DEFAULT_TIMEOUT,
                          help="seconds before the test is stopped")
    run_test.add_argument("--max-cost", type=float, default=onboarding.DEFAULT_MAX_COST_USD,
                          help="spending cap in USD passed to the CLI")
    uninstall = commands.add_parser(
        "uninstall", help="remove TaskWeave (installed by the TaskWeave installer); settings and jobs stay",
    )
    uninstall.add_argument("--remove-data", action="store_true", help="also remove the settings file and jobs")
    uninstall.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    update = commands.add_parser(
        "update", help="install the newest public release with its own installer (settings and jobs stay)",
    )
    update.add_argument("--check", action="store_true", help="only say whether a newer release exists")
    update.add_argument("--tag", help="install this release tag instead of the newest, for example v0.2.0rc4")
    return p


def run_run_test(args: argparse.Namespace) -> int:
    """Run the onboarding test in this process and print one JSON line. Exit 0 only on a pass."""
    if not 1 <= args.timeout <= 600 or not 0 < args.max_cost <= 5:
        print(json.dumps({"ok": False, "status": "not_started", "reply": "", "cli_version": None,
                          "retry": False,
                          "reason": "--timeout is 1-600 seconds and --max-cost is above 0 and at most 5."}))
        return 2
    result = onboarding.run_test(
        args.workspace, args.jobs_dir, args.claude_bin, args.timeout, args.max_cost)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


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

    if getattr(args, "support", False):
        from . import diagnostics

        print(diagnostics.support_report(report, target=f"profile {profile}" if profile else "environment"), end="")
    elif getattr(args, "json", False):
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
        if (os.environ.get(ENV_FOLDER_SETTINGS) or "").strip().lower() != "profile":
            raise ConfigError([str(exc)]) from None
        # A launcher from the Connect page carries every setting as a fallback; start with those and keep
        # trying the profile before each job (the live folder registry reports the problem in Health).
        print(f"TaskWeave: {exc} Using the launcher's copies of the settings for now.", file=sys.stderr)
        env = dict(os.environ)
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
    if getattr(args, "command", None) == "run-test":
        return run_run_test(args)
    if getattr(args, "command", None) == "uninstall":
        from . import maintenance

        return maintenance.run_uninstall(args.remove_data, args.yes)
    if getattr(args, "command", None) == "update":
        from . import maintenance

        return maintenance.run_update(args.check, args.tag, __version__)
    if args.setup_check and args.transport != "stdio":
        print("--setup-check works with --transport stdio only.", file=sys.stderr)
        return 2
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

    check_dir: Path | None = None
    if args.setup_check:
        # Everything else in the configuration is the real one; only the jobs folder is thrown away, so
        # no heartbeat, recovery or queued job of the real folder is touched.
        check_dir = Path(tempfile.mkdtemp(prefix="taskweave-setup-check-"))
        config = dataclasses.replace(config, jobs_dir=check_dir)
        logging.getLogger("taskweave_mcp").warning("Setup check: using a temporary jobs folder.")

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
        if check_dir is not None:
            shutil.rmtree(check_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
