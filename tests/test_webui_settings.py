"""Tests for WebUI settings defaults, `.env` parsing, logging and the CLI entry points.

Settings are evaluated at import time, so most checks import them in a fresh Python
process with a controlled environment and a temporary `AC_CONTROL_HOME`.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any, Dict, Optional
from unittest.mock import patch

from django.test import SimpleTestCase

import ac_control
from ac_control.cli import webui_main
from ac_control.webui.settings import _load_dotenv_file

SRC_DIR: Path = Path(ac_control.__file__).resolve().parents[1]
# The old built-in default key and the .env.example placeholder, both published in this repository.
PUBLISHED_KEYS: frozenset[str] = frozenset(
    {"change-me", "ac-control-public-repo-lan-only-default-key-change-in-home-env"}
)

PRINT_SETTINGS: str = textwrap.dedent(
    """
    import json
    import django
    from django.conf import settings
    django.setup()
    print(json.dumps({
        "DEBUG": settings.DEBUG,
        "ALLOWED_HOSTS": settings.ALLOWED_HOSTS,
        "SECRET_KEY": settings.SECRET_KEY,
        "TIME_ZONE": settings.TIME_ZONE,
        "MIDDLEWARE": settings.MIDDLEWARE,
        "DB_NAME": str(settings.DATABASES["default"]["NAME"]),
    }))
    """
)


def run_python(code: str, *, home: Path, env: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess[str]:
    """Run Python code in a fresh process with only the given environment.

    Args:
        code: Source passed to `python -c`.
        home: Directory used as both working directory and `AC_CONTROL_HOME`.
        env: Extra environment variables.

    Returns:
        Completed process with captured text output.

    """
    full_env: Dict[str, str] = {
        "PATH": os.defpath,
        "PYTHONPATH": str(SRC_DIR),
        "DJANGO_SETTINGS_MODULE": "ac_control.webui.settings",
        "AC_CONTROL_HOME": str(home),
    }
    full_env.update(env or {})
    return subprocess.run(  # nosec B603
        [sys.executable, "-c", code],
        cwd=home,
        env=full_env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def load_settings(home: Path, env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Import the settings in a fresh process and return the interesting values.

    Args:
        home: Temporary home directory.
        env: Extra environment variables.

    Returns:
        Selected settings values.

    """
    proc = run_python(PRINT_SETTINGS, home=home, env=env)
    if proc.returncode != 0:
        raise AssertionError(f"settings failed to load:\n{proc.stderr}")
    return json.loads(proc.stdout.splitlines()[-1])


class SettingsDefaultsTests(SimpleTestCase):
    """Safe defaults when no environment is set."""

    def setUp(self) -> None:
        """Create a temporary home with a units.yaml."""
        self.home: Path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.home / "units.yaml").write_text("units: []\n", encoding="utf-8")

    def test_defaults_are_safe_without_environment(self) -> None:
        """Without environment the settings are safe and the key is random."""
        first = load_settings(self.home)
        second = load_settings(self.home)
        self.assertFalse(first["DEBUG"])
        self.assertEqual(first["ALLOWED_HOSTS"], ["localhost", "127.0.0.1"])
        self.assertIn("django.middleware.csrf.CsrfViewMiddleware", first["MIDDLEWARE"])
        self.assertIn("django.middleware.clickjacking.XFrameOptionsMiddleware", first["MIDDLEWARE"])
        self.assertNotIn(first["SECRET_KEY"], PUBLISHED_KEYS)
        self.assertGreaterEqual(len(first["SECRET_KEY"]), 50)
        self.assertNotEqual(first["SECRET_KEY"], second["SECRET_KEY"])
        self.assertEqual(first["TIME_ZONE"], "UTC")
        self.assertEqual(first["DB_NAME"], str((self.home / "db.sqlite3").resolve()))

    def test_environment_values_are_used(self) -> None:
        """Environment values override the defaults."""
        values = load_settings(
            self.home,
            {
                "DJANGO_DEBUG": "true",
                "DJANGO_ALLOWED_HOSTS": "ac-vm.lan, 127.0.0.1",
                "DJANGO_SECRET_KEY": "a-real-secret-key-from-the-home-env",
                "AC_TIME_ZONE": "America/New_York",
                "TZ": "Europe/Berlin",
            },
        )
        self.assertTrue(values["DEBUG"])
        self.assertEqual(values["ALLOWED_HOSTS"], ["ac-vm.lan", "127.0.0.1"])
        self.assertEqual(values["SECRET_KEY"], "a-real-secret-key-from-the-home-env")
        self.assertEqual(values["TIME_ZONE"], "America/New_York")

    def test_env_example_placeholder_key_is_not_used(self) -> None:
        """The .env.example placeholder key is replaced by a random one."""
        values = load_settings(self.home, {"DJANGO_SECRET_KEY": "change-me"})
        self.assertNotEqual(values["SECRET_KEY"], "change-me")

    def test_posix_tz_values_do_not_crash_settings(self) -> None:
        """POSIX TZ values that Django rejects fall back to UTC."""
        self.assertEqual(load_settings(self.home, {"TZ": ":/etc/localtime"})["TIME_ZONE"], "UTC")
        self.assertEqual(load_settings(self.home, {"TZ": ""})["TIME_ZONE"], "UTC")
        self.assertEqual(load_settings(self.home, {"TZ": "Europe/Berlin"})["TIME_ZONE"], "Europe/Berlin")

    def test_sqlite_parent_directory_is_created_by_settings(self) -> None:
        """Settings create the SQLite file's parent directory."""
        values = load_settings(self.home, {"SQLITE_DB_PATH": "nested/data/state.sqlite3"})
        self.assertEqual(values["DB_NAME"], str((self.home / "nested/data/state.sqlite3").resolve()))
        self.assertTrue((self.home / "nested" / "data").is_dir())

    def test_errors_and_app_messages_are_logged_to_stderr(self) -> None:
        """Request errors and app messages are logged to stderr."""
        code: str = textwrap.dedent(
            """
            import logging
            import django
            django.setup()
            logging.getLogger("django.request").error("request-error-marker")
            logging.getLogger("ac_control.ac_manager.client").info("app-info-marker")
            """
        )
        proc = run_python(code, home=self.home, env={"DJANGO_DEBUG": "false"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("request-error-marker", proc.stderr)
        self.assertIn("app-info-marker", proc.stderr)


class DotenvParsingTests(SimpleTestCase):
    """`.env` lines written for a shell are read the way a shell would."""

    def test_export_bom_comments_and_quotes(self) -> None:
        """Export lines, a BOM, comments and quotes are read as a shell would."""
        text: str = (
            "﻿AC_T_FIRST=bom\n"
            "export AC_T_EXPORTED=1\n"
            "AC_T_INLINE=value # comment\n"
            "AC_T_HASH_INSIDE=a#b\n"
            'AC_T_QUOTED="has # hash" # trailing comment\n'
            "AC_T_SINGLE='single'\n"
            "AC_T_EQUALS=x=y\n"
            "# AC_T_COMMENTED=1\n"
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            env_file = Path(tmp_dir) / ".env"
            env_file.write_text(text, encoding="utf-8")
            with patch.dict(os.environ, {}, clear=False):
                _load_dotenv_file(env_file)
                values: Dict[str, Optional[str]] = {
                    key: os.environ.get(key)
                    for key in (
                        "AC_T_FIRST",
                        "AC_T_EXPORTED",
                        "AC_T_INLINE",
                        "AC_T_HASH_INSIDE",
                        "AC_T_QUOTED",
                        "AC_T_SINGLE",
                        "AC_T_EQUALS",
                        "AC_T_COMMENTED",
                    )
                }
        self.assertEqual(
            values,
            {
                "AC_T_FIRST": "bom",
                "AC_T_EXPORTED": "1",
                "AC_T_INLINE": "value",
                "AC_T_HASH_INSIDE": "a#b",
                "AC_T_QUOTED": "has # hash",
                "AC_T_SINGLE": "single",
                "AC_T_EQUALS": "x=y",
                "AC_T_COMMENTED": None,
            },
        )


class ManageAndWebuiCommandTests(SimpleTestCase):
    """CLI entry points outside a home and with explicit options."""

    def setUp(self) -> None:
        """Create an empty directory that is not an ac-control-home."""
        self.empty: Path = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_manage_honours_the_settings_option(self) -> None:
        """ac-control-manage honours --settings."""
        (self.empty / "units.yaml").write_text("units: []\n", encoding="utf-8")
        proc = run_python(
            "from ac_control.cli import manage_main\n"
            "manage_main(['ac-control-manage', 'check', '--settings=definitely.not.a.module'])",
            home=self.empty,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("definitely", proc.stderr)

    def test_commands_outside_a_home_fail_clearly_without_a_stray_database(self) -> None:
        """Commands outside a home fail clearly and leave no stray database."""
        for command in ("poll_units", "sync_home_config", "push_ota"):
            with self.subTest(command=command):
                proc = run_python(
                    f"from ac_control.cli import manage_main\nmanage_main(['ac-control-manage', '{command}'])",
                    home=self.empty,
                )
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertIn("No units.yaml found", proc.stderr)
        self.assertEqual(list(self.empty.iterdir()), [])

        check = run_python(
            "from ac_control.cli import manage_main\nmanage_main(['ac-control-manage', 'check'])",
            home=self.empty,
        )
        self.assertIn("ac_manager.W001", check.stdout + check.stderr)

    def test_webui_refuses_a_home_without_units_yaml(self) -> None:
        """ac-control-webui refuses a home without units.yaml."""
        proc = run_python(
            "from unittest.mock import patch\n"
            "from ac_control.cli import webui_main\n"
            "with patch('os.execv'), patch('ac_control.cli._run_manage_subcommand'):\n"
            "    webui_main(['--home-dir', '.'])\n",
            home=self.empty,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("no units.yaml found", proc.stderr)

    def test_dev_server_binds_loopback_unless_told_otherwise(self) -> None:
        """The first exec is the server that really starts; check its own address argument."""
        launches: Dict[str, list[str]] = {}
        for label, argv, env in (
            ("dev", ["--dev"], {}),
            ("dev-env-bind", ["--dev"], {"WEBUI_BIND": "0.0.0.0:9000"}),
            ("prod", [], {}),
        ):
            with (
                patch.dict(os.environ, env, clear=False),
                patch("ac_control.cli._run_manage_subcommand"),
                # A real execv never returns, so the mocked one stops webui_main as well.
                patch("os.execv", side_effect=SystemExit) as launch,
                self.assertRaises(SystemExit),
            ):
                if not env:
                    os.environ.pop("WEBUI_BIND", None)
                webui_main(argv)
            self.assertEqual(launch.call_count, 1, label)
            launches[label] = launch.call_args.args[1]
        for label, bind in (("dev", "127.0.0.1:8000"), ("dev-env-bind", "0.0.0.0:9000")):
            with self.subTest(label=label):
                dev: list[str] = launches[label]
                self.assertIn("'runserver', sys.argv[1]", dev[2], "the dev server takes its address from argv")
                self.assertEqual(dev[3:], [bind])
        prod: list[str] = launches["prod"]
        self.assertEqual(prod[1:3], ["-m", "gunicorn"])
        self.assertEqual(prod[prod.index("--bind") + 1], "0.0.0.0:8000")

    def test_startup_sync_shows_each_note_once(self) -> None:
        """At start-up each sync note reaches stdout or stderr (the journal under systemd) exactly once."""
        (self.empty / "units.yaml").write_text(
            'units:\n  - slug: "keep"\n    host: "192.0.2.10"\n    button_gpio: 27\n'
            '  - slug: "gone"\n    host: "192.0.2.11"\n    button_gpio: 27\n',
            encoding="utf-8",
        )
        proc = run_python(
            "from unittest.mock import patch\n"
            "from ac_control.cli import webui_main\n"
            "with patch('os.execv') as launch:\n"
            "    webui_main(['--home-dir', '.'])\n"
            "print('EXECV_CALLS', launch.call_count)\n",
            home=self.empty,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("EXECV_CALLS 1", proc.stdout, "the server would have started")
        journal: str = proc.stdout + proc.stderr
        reason: str = "'button_gpio' is no longer used (the design has no physical switch) and is ignored; remove it"
        for note in (
            f"units.yaml: entry 1 ('keep'): {reason}",
            f"units.yaml: entry 2 ('gone'): {reason}",
            "schedules.yaml not found; schedules left unchanged",
        ):
            with self.subTest(note=note):
                self.assertEqual(journal.count(note), 1, journal)
                self.assertIn(note, proc.stdout, "the sync_home_config command prints the notes")

    def test_a_failed_startup_sync_stops_the_webui(self) -> None:
        """An invalid units.yaml is fatal at start-up and names the file and field."""
        (self.empty / "units.yaml").write_text('units:\n  - slug: "x"\n    port: abc\n', encoding="utf-8")
        proc = run_python(
            "from unittest.mock import patch\n"
            "from ac_control.cli import webui_main\n"
            "with patch('os.execv') as launch:\n"
            "    try:\n"
            "        webui_main(['--home-dir', '.'])\n"
            "    finally:\n"
            "        print('EXECV_CALLS', launch.call_count)\n",
            home=self.empty,
        )
        self.assertNotEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("units.yaml", proc.stderr)
        self.assertIn("'port'", proc.stderr)
        self.assertIn("EXECV_CALLS 0", proc.stdout, "no server was started")
