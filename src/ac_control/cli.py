"""CLI entry points for the public `ac-control` Python package.

Provides console scripts installed into any consuming project's environment (such as
a private `ac-control-home` repo) without needing raw source checkouts on `PYTHONPATH`.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

from ac_control.rpi_agent.server import main as rpi_agent_main
from ac_control.smoke_check import wait_and_run_smoke_check

SETTINGS_MODULE: str = "ac_control.webui.settings"


def manage_main(argv: Optional[list[str]] = None) -> None:
    """Run Django management commands using the `ac_control.webui.settings` module.

    Args:
        argv: Optional command-line argument list (defaults to `sys.argv`).

    """
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", SETTINGS_MODULE)
    from django.core.management import execute_from_command_line

    # Settings must not be touched before Django parses --settings/--pythonpath.
    args: list[str] = list(argv) if argv is not None else sys.argv
    execute_from_command_line(args)


def _run_manage_subcommand(subargs: list[str]) -> None:
    """Invoke a Django management subcommand in a clean child process before `execv`.

    Args:
        subargs: Management command arguments (e.g., `["migrate", "--noinput"]`).

    """
    cmd: list[str] = [
        sys.executable,
        "-c",
        (
            "import os, sys; "
            f"os.environ.setdefault('DJANGO_SETTINGS_MODULE', '{SETTINGS_MODULE}'); "
            "from django.core.management import execute_from_command_line; "
            "execute_from_command_line(['ac-control-manage', *sys.argv[1:]])"
        ),
        *subargs,
    ]
    subprocess.run(cmd, check=True)  # nosec B603


def webui_main(argv: Optional[list[str]] = None) -> None:
    """Migrate SQLite, sync `AC_CONTROL_HOME` YAML, and launch the single-worker WebUI.

    Args:
        argv: Optional CLI argument list (defaults to `sys.argv[1:]`).

    """
    parser = argparse.ArgumentParser(
        prog="ac-control-webui",
        description="Run the Mitsubishi CN105 single-worker Django + SQLite WebUI.",
    )
    parser.add_argument(
        "--bind",
        help="Listen address:port (default: WEBUI_BIND env var, else 0.0.0.0:8000, or 127.0.0.1:8000 with --dev).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        help=(
            "Gunicorn worker timeout in seconds (default: WEBUI_TIMEOUT env var or 30): how long the worker process "
            "may hang before Gunicorn replaces it. It does not end a request that takes long."
        ),
    )
    parser.add_argument(
        "--home-dir",
        default="",
        help="Override AC_CONTROL_HOME path containing units.yaml, schedules.yaml, and .env.",
    )
    parser.add_argument(
        "--dev",
        action="store_true",
        help="Run Django's dev server (--noreload) with DEBUG=true.",
    )
    parser.add_argument(
        "--skip-migrate",
        action="store_true",
        help="Skip running `migrate --noinput` on startup.",
    )
    parser.add_argument(
        "--skip-sync",
        action="store_true",
        help="Skip syncing `units.yaml` / `schedules.yaml` on startup.",
    )
    args = parser.parse_args(argv)

    if args.home_dir:
        os.environ["AC_CONTROL_HOME"] = str(Path(args.home_dir).expanduser().resolve())

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", SETTINGS_MODULE)
    os.environ.setdefault("DJANGO_DEBUG", "true" if args.dev else "false")

    from django.conf import settings

    # Loading settings also reads the home `.env`, which may set WEBUI_BIND and WEBUI_TIMEOUT.
    home_dir: Path = Path(settings.AC_CONTROL_HOME)
    if not (home_dir / "units.yaml").is_file():
        sys.exit(
            f"ac-control-webui: no units.yaml found in {home_dir}. Run it inside your ac-control-home "
            "checkout, pass --home-dir, or set AC_CONTROL_HOME."
        )
    # The dev server shows DEBUG tracebacks, so it stays on loopback unless a bind is chosen.
    default_bind: str = "127.0.0.1:8000" if args.dev else "0.0.0.0:8000"
    bind: str = args.bind if args.bind is not None else os.environ.get("WEBUI_BIND", default_bind)
    timeout: str = str(args.timeout) if args.timeout is not None else os.environ.get("WEBUI_TIMEOUT", "30")

    if not args.skip_migrate:
        _run_manage_subcommand(["migrate", "--noinput"])
    if not args.skip_sync:
        _run_manage_subcommand(["sync_home_config"])

    if args.dev:
        os.execv(  # nosec B606
            sys.executable,
            [
                sys.executable,
                "-c",
                (
                    "import os, sys; "
                    f"os.environ.setdefault('DJANGO_SETTINGS_MODULE', '{SETTINGS_MODULE}'); "
                    "from django.core.management import execute_from_command_line; "
                    "execute_from_command_line(['ac-control-manage', 'runserver', sys.argv[1], '--noreload'])"
                ),
                bind,
            ],
        )

    # Replace wrapper process so systemd signals reach Gunicorn directly (--workers 1 avoids SQLite locks).
    os.execv(  # nosec B606
        sys.executable,
        [
            sys.executable,
            "-m",
            "gunicorn",
            "ac_control.webui.wsgi:application",
            "--bind",
            bind,
            "--workers",
            "1",
            # The threaded worker sets a connection that sends nothing (a browser opens spare ones) aside after 5 s;
            # the sync worker would wait on it until it was killed. Its one thread handles every request, so all
            # SQLite work stays there.
            "--worker-class",
            "gthread",
            "--threads",
            "1",
            "--timeout",
            timeout,
            "--access-logfile",
            "-",
            "--error-logfile",
            "-",
            # Gunicorn 25.1+ otherwise opens a control socket that can change the worker count at runtime.
            "--no-control-socket",
        ],
    )


def agent_main() -> None:
    """Launch the Raspberry Pi Zero 2 W CN105 HTTP + GPIO + OTA agent."""
    rpi_agent_main()


def smoke_main(argv: Optional[list[str]] = None) -> None:
    """Run the post-deploy HTTP smoke check against a running WebUI instance.

    Args:
        argv: Optional CLI argument list (defaults to `sys.argv[1:]`).

    """
    parser = argparse.ArgumentParser(
        prog="ac-control-smoke",
        description="Verify dashboard HTML, static JS, and /api/overview of a running WebUI.",
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("AC_WEBUI_BASE_URL", "http://127.0.0.1:8000"),
        help="Base URL of the WebUI (default: AC_WEBUI_BASE_URL or http://127.0.0.1:8000).",
    )
    parser.add_argument(
        "--attempts",
        type=int,
        default=15,
        help="Maximum retry attempts while Gunicorn finishes booting (default: 15).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=2.0,
        help="Seconds between retry attempts (default: 2.0).",
    )
    args = parser.parse_args(argv)
    try:
        wait_and_run_smoke_check(args.url, attempts=args.attempts, delay_seconds=args.delay)
    except Exception as exc:
        print(f"SMOKE CHECK FAILED: {exc}", file=sys.stderr)
        sys.exit(1)
