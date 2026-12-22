"""Tests for syncing `units.yaml` and `schedules.yaml` into SQLite."""

from __future__ import annotations

import logging
import tempfile
import textwrap
from contextlib import contextmanager, redirect_stdout
from io import StringIO
from pathlib import Path
from typing import Any, Generator
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings

from ac_control.ac_manager.config_loader import get_home_config_metadata, sync_from_home_config
from ac_control.ac_manager.models import ACSchedule, ACUnit, CommandLog

# The units.yaml entry printed on guide page 21, which the builder types in place of the starter's two units.
GUIDE_UNITS: str = """
units:
  - slug: "living-room"
    name: "Living Room AC"
    host: "ac-living-room.local"
    port: 8081
"""

EXAMPLE_HOME: Path = Path(__file__).resolve().parents[1] / "examples" / "ac-control-home"

UNITS_KEEP_AND_GONE: str = """
settings:
  home_name: "Test Home"
units:
  - slug: "keep"
    name: "Keep AC"
    host: "192.0.2.10"
    port: 8081
  - slug: "gone"
    name: "Gone AC"
    host: "192.0.2.11"
    port: 8081
"""

UNITS_KEEP_ONLY: str = """
units:
  - slug: "keep"
    name: "Keep AC"
    host: "192.0.2.10"
    port: 8081
"""

SCHEDULES_BOTH: str = """
schedules:
  - name: "Gone Morning Off"
    unit_slug: "gone"
    time: "07:30"
    action:
      power: "OFF"
  - name: "Keep Night"
    unit_slug: "keep"
    time: "22:30"
    action:
      power: "ON"
      mode: "COOL"
      target_temp: 20.5
"""

SCHEDULES_KEEP_ONLY: str = """
schedules:
  - name: "Keep Night"
    unit_slug: "keep"
    time: "22:30"
    action:
      power: "ON"
      mode: "COOL"
      target_temp: 20.5
"""


class HomeConfigSyncTests(TestCase):
    """Sync semantics: YAML is the source of truth, but nothing is pruned on a bad or missing file."""

    def setUp(self) -> None:
        """Point `AC_CONTROL_HOME` at an empty temporary home."""
        self.home: Path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(override_settings(AC_CONTROL_HOME=self.home))

    def write(self, name: str, text: str) -> None:
        """Write a YAML file into the temporary home.

        Args:
            name: File name.
            text: YAML text (dedented before writing).

        """
        (self.home / name).write_text(textwrap.dedent(text), encoding="utf-8")

    def snapshot(self) -> tuple[list[Any], list[Any]]:
        """Return the synced rows without timestamps.

        Returns:
            Tuple of unit rows and schedule rows.

        """
        units = list(ACUnit.objects.order_by("slug").values_list("slug", "name", "host", "port", "enabled"))
        schedules = list(
            ACSchedule.objects.order_by("name").values_list(
                "name", "unit__slug", "time_of_day", "days_csv", "enabled", "power", "mode", "target_temp"
            )
        )
        return units, schedules

    def test_removed_unit_is_disabled_and_keeps_its_logs(self) -> None:
        """A unit removed from units.yaml is disabled and keeps its logs."""
        self.write("units.yaml", UNITS_KEEP_AND_GONE)
        self.write("schedules.yaml", SCHEDULES_BOTH)
        sync_from_home_config()
        gone = ACUnit.objects.get(slug="gone")
        CommandLog.objects.create(unit=gone, source="webui", summary="power=ON", success=True)

        self.write("units.yaml", UNITS_KEEP_ONLY)
        self.write("schedules.yaml", SCHEDULES_KEEP_ONLY)
        counts = sync_from_home_config()

        self.assertEqual(counts["units_disabled"], 1)
        self.assertEqual(counts["schedules_deleted"], 1)
        self.assertFalse(ACUnit.objects.get(slug="gone").enabled)
        self.assertTrue(ACUnit.objects.get(slug="keep").enabled)
        self.assertEqual(CommandLog.objects.filter(unit__slug="gone").count(), 1)
        self.assertEqual(list(ACSchedule.objects.values_list("name", flat=True)), ["Keep Night"])

    def test_the_starters_schedules_sync_with_the_guides_units(self) -> None:
        """A builder who types guide page 21's `units:` and keeps the starter's schedules.yaml gets a working home."""
        self.write("units.yaml", GUIDE_UNITS)
        self.write("schedules.yaml", (EXAMPLE_HOME / "schedules.yaml").read_text(encoding="utf-8"))
        counts = sync_from_home_config()
        self.assertEqual((counts["units"], counts["schedules"]), (1, 2))
        self.assertEqual(
            list(ACSchedule.objects.values_list("name", "unit__slug", "time_of_day", "power")),
            [
                ("Living Room Morning Off", "living-room", "07:30", "OFF"),
                ("Living Room Night Quiet Cool", "living-room", "22:30", "ON"),
            ],
        )

    def test_renamed_unit_and_schedule_replace_the_old_rows(self) -> None:
        """Renamed units and schedules replace their old rows."""
        self.write("units.yaml", UNITS_KEEP_ONLY)
        self.write("schedules.yaml", SCHEDULES_KEEP_ONLY)
        sync_from_home_config()

        self.write("units.yaml", UNITS_KEEP_ONLY.replace('"keep"', '"kept"'))
        self.write(
            "schedules.yaml",
            SCHEDULES_KEEP_ONLY.replace('"keep"', '"kept"').replace("Keep Night", "Kept Late Night"),
        )
        sync_from_home_config()

        self.assertFalse(ACUnit.objects.get(slug="keep").enabled)
        self.assertTrue(ACUnit.objects.get(slug="kept").enabled)
        self.assertEqual(
            list(ACSchedule.objects.values_list("name", "unit__slug")),
            [("Kept Late Night", "kept")],
        )

    def test_missing_files_prune_nothing(self) -> None:
        """Missing YAML files leave every unit and schedule in place."""
        self.write("units.yaml", UNITS_KEEP_AND_GONE)
        self.write("schedules.yaml", SCHEDULES_BOTH)
        sync_from_home_config()
        before = self.snapshot()

        (self.home / "units.yaml").unlink()
        (self.home / "schedules.yaml").unlink()
        counts = sync_from_home_config()

        self.assertEqual(self.snapshot(), before)
        self.assertEqual(counts["units_disabled"], 0)
        self.assertEqual(counts["schedules_deleted"], 0)
        self.assertEqual(len(counts["notes"]), 2)

    def test_unparseable_file_raises_and_changes_nothing(self) -> None:
        """An unparseable file raises a CommandError and changes nothing."""
        self.write("units.yaml", UNITS_KEEP_AND_GONE)
        self.write("schedules.yaml", SCHEDULES_BOTH)
        sync_from_home_config()
        before = self.snapshot()

        self.write("units.yaml", "units: [\n  - slug: keep\n")
        with self.assertRaises(CommandError) as ctx:
            sync_from_home_config()
        self.assertIn("units.yaml", str(ctx.exception))
        self.assertIn("cannot be parsed", str(ctx.exception))
        self.assertEqual(self.snapshot(), before)

    def test_file_without_top_level_key_prunes_nothing(self) -> None:
        """A file without its top-level key prunes nothing."""
        self.write("units.yaml", UNITS_KEEP_AND_GONE)
        self.write("schedules.yaml", SCHEDULES_BOTH)
        sync_from_home_config()
        before = self.snapshot()

        self.write("units.yaml", 'settings:\n  home_name: "Only settings"\n')
        self.write("schedules.yaml", "# all schedules removed for now\n")
        counts = sync_from_home_config()

        self.assertEqual(self.snapshot(), before)
        self.assertEqual(counts["units_disabled"], 0)
        self.assertEqual(counts["schedules_deleted"], 0)

    def test_empty_keys_mean_empty_lists(self) -> None:
        """An empty units: or schedules: key means an empty list."""
        self.write("units.yaml", UNITS_KEEP_AND_GONE)
        self.write("schedules.yaml", SCHEDULES_BOTH)
        sync_from_home_config()

        self.write("schedules.yaml", "# all schedules removed for now\nschedules:\n")
        counts = sync_from_home_config()
        self.assertEqual(counts["schedules_deleted"], 2)
        self.assertFalse(ACSchedule.objects.exists())
        self.assertEqual(ACUnit.objects.filter(enabled=True).count(), 2)

        self.write("units.yaml", "settings:\nunits:\n")
        counts = sync_from_home_config()
        self.assertEqual(counts["units_disabled"], 2)
        self.assertFalse(ACUnit.objects.filter(enabled=True).exists())
        # An empty settings key keeps the dashboard metadata working.
        self.assertEqual(get_home_config_metadata()["home_name"], "Mitsubishi AC Control")

    def test_sync_twice_is_idempotent(self) -> None:
        """A second sync of the same files changes nothing."""
        self.write("units.yaml", UNITS_KEEP_AND_GONE)
        self.write("schedules.yaml", SCHEDULES_BOTH)
        first = sync_from_home_config()
        after_first = self.snapshot()
        second = sync_from_home_config()

        self.assertEqual(self.snapshot(), after_first)
        self.assertEqual((first["units_created"], first["schedules_created"]), (2, 2))
        for key in ("units_created", "units_disabled", "schedules_created", "schedules_deleted"):
            self.assertEqual(second[key], 0, key)
        self.assertEqual((second["units"], second["schedules"]), (2, 2))

    def test_readded_unit_is_enabled_again(self) -> None:
        """A unit added back to units.yaml is enabled again."""
        self.write("units.yaml", UNITS_KEEP_AND_GONE)
        sync_from_home_config()
        self.write("units.yaml", UNITS_KEEP_ONLY)
        sync_from_home_config()
        self.assertFalse(ACUnit.objects.get(slug="gone").enabled)

        self.write("units.yaml", UNITS_KEEP_AND_GONE)
        sync_from_home_config()
        self.assertTrue(ACUnit.objects.get(slug="gone").enabled)

    def test_edited_host_and_port_are_updated_on_resync(self) -> None:
        """An edited host and port are stored on the next sync."""
        self.write("units.yaml", UNITS_KEEP_ONLY)
        sync_from_home_config()
        self.write("units.yaml", UNITS_KEEP_ONLY.replace("192.0.2.10", "192.0.2.99").replace("8081", "9090"))
        sync_from_home_config()
        unit = ACUnit.objects.get(slug="keep")
        self.assertEqual((unit.host, unit.port), ("192.0.2.99", 9090))

    def test_yaml_booleans_for_on_and_off_map_to_power(self) -> None:
        """Unquoted ON and OFF (YAML booleans) map to power values."""
        self.write("units.yaml", UNITS_KEEP_ONLY)
        self.write(
            "schedules.yaml",
            """
            schedules:
              - name: "Unquoted Off"
                unit_slug: "keep"
                time: "07:30"
                action:
                  power: OFF
              - name: "Unquoted On"
                unit_slug: "keep"
                time: "22:30"
                action:
                  power: ON
            """,
        )
        sync_from_home_config()
        self.assertEqual(ACSchedule.objects.get(name="Unquoted Off").power, "OFF")
        self.assertEqual(ACSchedule.objects.get(name="Unquoted On").power, "ON")

    def test_scalar_action_is_rejected(self) -> None:
        """A schedule action that is not a mapping is rejected."""
        self.write("units.yaml", UNITS_KEEP_ONLY)
        self.write(
            "schedules.yaml",
            """
            schedules:
              - name: "Bedroom Morning Off"
                unit_slug: "keep"
                time: "07:30"
                action: OFF
            """,
        )
        with self.assertRaises(CommandError) as ctx:
            sync_from_home_config()
        self.assertIn("schedules.yaml", str(ctx.exception))
        self.assertIn("'action'", str(ctx.exception))
        self.assertFalse(ACSchedule.objects.exists())

    def test_unquoted_time_is_rejected(self) -> None:
        """An unquoted schedule time, which YAML reads as a number, is rejected."""
        self.write("units.yaml", UNITS_KEEP_ONLY)
        self.write(
            "schedules.yaml",
            """
            schedules:
              - name: "Late"
                unit_slug: "keep"
                time: 22:30
            """,
        )
        with self.assertRaises(CommandError) as ctx:
            sync_from_home_config()
        message = str(ctx.exception)
        self.assertIn("schedules.yaml", message)
        self.assertIn("entry 1 ('Late')", message)
        self.assertIn("'time' must be quoted", message)

    def test_times_and_days_are_normalised(self) -> None:
        """Schedule times are zero-padded and days lower-cased."""
        self.write("units.yaml", UNITS_KEEP_ONLY)
        self.write(
            "schedules.yaml",
            """
            schedules:
              - name: "Early"
                unit_slug: "keep"
                time: "7:05"
                days: "Mon, tue"
                enabled: false
            """,
        )
        sync_from_home_config()
        schedule = ACSchedule.objects.get(name="Early")
        self.assertEqual((schedule.time_of_day, schedule.days_csv, schedule.enabled), ("07:05", "mon,tue", False))

    def test_bad_values_name_the_file_entry_and_field(self) -> None:
        """Every invalid value names its file, entry and field."""
        unit_cases: list[tuple[str, str]] = [
            ('units:\n  - slug: "a"\n    port: abc\n', "'port'"),
            # Superscript digits pass str.isdigit() but int() rejects them.
            ('units:\n  - slug: "a"\n    port: "²"\n', "'port'"),
            ('units:\n  - slug: "a"\n    led_gpio: "1²"\n', "'led_gpio'"),
            ('units:\n  - slug: "a"\n    enabled: "false"\n', "'enabled'"),
            ('units:\n  - slug: "Living Room"\n', "'slug'"),
            ('units:\n  - slug: "a"\n  - slug: "a"\n', "'slug' repeats entry 1"),
            ('units:\n  - slug: "a"\n    defaults:\n      mode: "WARM"\n', "'defaults.mode'"),
            ('units:\n  - slug: "a"\n    host: "http://192.0.2.1"\n', "'host'"),
            ('units:\n  - name: "No slug"\n', "'slug' is required"),
            ("units:\n  a: 1\n", "'units' must be a list"),
        ]
        for text, expected in unit_cases:
            with self.subTest(units=text):
                self.write("units.yaml", text)
                with self.assertRaises(CommandError) as ctx:
                    sync_from_home_config()
                self.assertIn("units.yaml", str(ctx.exception))
                self.assertIn(expected, str(ctx.exception))

        self.write("units.yaml", UNITS_KEEP_ONLY)
        schedule_cases: list[tuple[str, str]] = [
            ('  - name: "S"\n    unit_slug: "missing"\n    time: "07:30"\n', "'unit_slug'"),
            ('  - name: "S"\n    unit_slug: "keep"\n    time: "25:99"\n', "'time'"),
            ('  - name: "S"\n    unit_slug: "keep"\n    time: "07:30"\n    days: ["funday"]\n', "'days'"),
            (
                '  - name: "S"\n    unit_slug: "keep"\n    time: "07:30"\n    action:\n      wide_vane: "<<"\n',
                "'action.wide_vane' is not supported",
            ),
            (
                '  - name: "S"\n    unit_slug: "keep"\n    time: "07:30"\n    action:\n      fan_speed: "TURBO"\n',
                "'action.fan_speed'",
            ),
            ('  - name: "S"\n    unit_slug: "keep"\n    time: "07:30"\n    enabled: "no"\n', "'enabled'"),
        ]
        for text, expected in schedule_cases:
            with self.subTest(schedules=text):
                self.write("schedules.yaml", "schedules:\n" + text)
                with self.assertRaises(CommandError) as ctx:
                    sync_from_home_config()
                self.assertIn("schedules.yaml", str(ctx.exception))
                self.assertIn("entry 1", str(ctx.exception))
                self.assertIn(expected, str(ctx.exception))
        self.assertFalse(ACUnit.objects.exists())

    def test_obsolete_button_gpio_is_ignored_with_a_note(self) -> None:
        """A home file from before the switch was removed still syncs; the sync names each entry's key to delete."""
        # A legacy file may have `button_gpio: 27` on every unit; even a value that was never valid is only noted.
        self.write(
            "units.yaml",
            UNITS_KEEP_AND_GONE.replace("    port: 8081\n", "    port: 8081\n    button_gpio: 27\n", 1).replace(
                '    host: "192.0.2.11"\n', '    host: "192.0.2.11"\n    button_gpio: "none"\n'
            ),
        )
        counts = sync_from_home_config()
        self.assertEqual(counts["units"], 2)
        self.assertEqual(ACUnit.objects.filter(enabled=True).count(), 2)
        reason: str = "'button_gpio' is no longer used (the design has no physical switch) and is ignored; remove it"
        units_path: Path = self.home / "units.yaml"
        self.assertEqual(
            [n for n in counts["notes"] if "button_gpio" in n],
            [f"{units_path}: entry 1 ('keep'): {reason}", f"{units_path}: entry 2 ('gone'): {reason}"],
        )
        out = StringIO()
        call_command("sync_home_config", stdout=out)
        self.assertIn(f"units.yaml: entry 1 ('keep'): {reason}", out.getvalue())
        self.assertIn("Synced 2 units", out.getvalue())

    def test_only_button_gpio_is_an_obsolete_key(self) -> None:
        """The rule is narrow: other unknown unit keys stay silently ignored, as before."""
        self.write("units.yaml", UNITS_KEEP_ONLY.replace("    port: 8081\n", "    port: 8081\n    colour: blue\n"))
        counts = sync_from_home_config()
        self.assertEqual(counts["units"], 1)
        self.assertFalse([n for n in counts["notes"] if "colour" in n], counts["notes"])

    def test_numeric_fan_and_vane_defaults_are_accepted(self) -> None:
        """Numeric fan and vane defaults are accepted as steps."""
        self.write(
            "units.yaml",
            """
            units:
              - slug: "numeric"
                name: ""
                defaults:
                  fan_speed: 2
                  vane: 3
                  target_temp: 21
            """,
        )
        sync_from_home_config()
        unit = ACUnit.objects.get(slug="numeric")
        self.assertEqual((unit.name, unit.fan_speed, unit.vane, unit.target_temp), ("numeric", "2", "3", 21.0))

    def test_example_home_syncs_cleanly(self) -> None:
        """The bundled example home syncs without errors."""
        with override_settings(AC_CONTROL_HOME=EXAMPLE_HOME):
            counts = sync_from_home_config()
            meta = get_home_config_metadata()
        self.assertEqual((counts["units"], counts["schedules"]), (2, 2))
        self.assertEqual(counts["notes"], [], "the example home carries no obsolete keys")
        self.assertEqual(meta["display_temp_unit"], "C")
        self.assertEqual(
            sorted(ACSchedule.objects.values_list("time_of_day", "power")),
            [("07:30", "OFF"), ("22:30", "ON")],
        )

    def test_sync_command_requires_units_yaml_and_reports_removals(self) -> None:
        """sync_home_config needs units.yaml and reports disabled units."""
        with self.assertRaises(CommandError) as ctx:
            call_command("sync_home_config")
        self.assertIn("No units.yaml found", str(ctx.exception))

        self.write("units.yaml", UNITS_KEEP_AND_GONE)
        call_command("sync_home_config", stdout=StringIO())
        self.write("units.yaml", UNITS_KEEP_ONLY)
        out = StringIO()
        call_command("sync_home_config", stdout=out)
        self.assertIn("1 disabled", out.getvalue())
        self.assertIn("schedules.yaml not found", out.getvalue())

    def test_metadata_falls_back_on_bad_settings(self) -> None:
        """Bad or missing settings fall back to safe dashboard defaults."""
        self.write(
            "units.yaml",
            'settings:\n  home_name: ["x"]\n  display_temp_unit: "K"\n  poll_interval_seconds: 1\nunits: []\n',
        )
        meta = get_home_config_metadata()
        self.assertEqual(meta["home_name"], "Mitsubishi AC Control")
        self.assertEqual(meta["display_temp_unit"], "C")
        self.assertEqual(meta["poll_interval_seconds"], 5)

        self.write("units.yaml", 'settings:\n  poll_interval_seconds: "soon"\n')
        self.assertEqual(get_home_config_metadata()["poll_interval_seconds"], 15)
        self.write("units.yaml", "settings: [\n")
        self.assertEqual(get_home_config_metadata()["poll_interval_seconds"], 15)


class RecordingHandler(logging.Handler):
    """Logging handler that keeps every formatted record."""

    def __init__(self) -> None:
        """Start with no records."""
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        """Keep one record as `LEVEL logger: message`.

        Args:
            record: The log record.

        """
        self.lines.append(f"{record.levelname} {record.name}: {record.getMessage()}")


@contextmanager
def recorded_ac_control_logs() -> Generator[list[str]]:
    """Record everything the `ac_control` loggers emit, at any level, while the block runs.

    Yields:
        The list that receives one line per record.

    """
    handler: RecordingHandler = RecordingHandler()
    root: logging.Logger = logging.getLogger("ac_control")
    old_level: int = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield handler.lines
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)


class SyncNoteOutputTests(TestCase):
    """Each sync note is shown once per sync: printed by the command, logged by the WebUI views, never both."""

    def setUp(self) -> None:
        """Create a home whose two units still carry `button_gpio` and which has no schedules.yaml."""
        self.home: Path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(override_settings(AC_CONTROL_HOME=self.home))
        (self.home / "units.yaml").write_text(
            UNITS_KEEP_AND_GONE.replace("    port: 8081\n", "    port: 8081\n    button_gpio: 27\n"), encoding="utf-8"
        )
        reason: str = "'button_gpio' is no longer used (the design has no physical switch) and is ignored; remove it"
        self.notes: list[str] = [
            f"{self.home / 'units.yaml'}: entry 1 ('keep'): {reason}",
            f"{self.home / 'units.yaml'}: entry 2 ('gone'): {reason}",
            f"{self.home / 'schedules.yaml'} not found; schedules left unchanged",
        ]
        # The views ask each unit's agent for its state after a sync; no agent is reachable here.
        self.enterContext(patch("ac_control.ac_manager.client._http_json", side_effect=ConnectionRefusedError))

    def assert_each_note_once(self, shown: list[str], hidden: list[str], where: str) -> None:
        """Check that each note appears in exactly one entry of `shown` and nowhere in `hidden`.

        Args:
            shown: Lines where each note must appear once.
            hidden: Lines where no note may appear.
            where: Name of the path, for failure messages.

        """
        for note in self.notes:
            self.assertEqual(sum(line.count(note) for line in shown), 1, f"{where}: {note!r} in {shown}")
            self.assertEqual(sum(line.count(note) for line in hidden), 0, f"{where}: {note!r} in {hidden}")

    def test_loader_returns_the_notes_without_logging_them(self) -> None:
        """`sync_from_home_config` hands the notes to its caller and logs none of them itself."""
        with recorded_ac_control_logs() as logs:
            counts: dict[str, Any] = sync_from_home_config()
        self.assertEqual(sorted(counts["notes"]), sorted(self.notes))
        self.assert_each_note_once(counts["notes"], logs, "loader")

    def test_command_prints_each_note_once_and_logs_none(self) -> None:
        """`sync_home_config` (run at every WebUI start) prints each note once on stdout; nothing is logged."""
        out: StringIO = StringIO()
        err: StringIO = StringIO()
        with recorded_ac_control_logs() as logs:
            call_command("sync_home_config", stdout=out, stderr=err)
        printed: list[str] = out.getvalue().splitlines()
        self.assert_each_note_once(printed, [*logs, err.getvalue()], "sync_home_config")
        self.assertIn("Synced 2 units and 0 schedules", out.getvalue())

    def test_dashboard_sync_logs_each_note_once_and_prints_none(self) -> None:
        """`POST /api/sync-config` logs each note once as a WARNING and prints nothing; the reply lists them."""
        stdout: StringIO = StringIO()
        with recorded_ac_control_logs() as logs, redirect_stdout(stdout):
            resp = self.client.post("/api/sync-config")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(sorted(resp.json()["synced"]["notes"]), sorted(self.notes))
        self.assert_each_note_once(logs, [stdout.getvalue()], "/api/sync-config")
        for note in self.notes:
            self.assertIn(f"WARNING ac_control.ac_manager.views: {note}", logs)

    def test_first_request_sync_logs_each_note_once(self) -> None:
        """The sync a first request runs on an empty database logs each note once as well."""
        self.assertFalse(ACUnit.objects.exists())
        stdout: StringIO = StringIO()
        with recorded_ac_control_logs() as logs, redirect_stdout(stdout):
            resp = self.client.get("/api/overview")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(ACUnit.objects.count(), 2)
        self.assert_each_note_once(logs, [stdout.getvalue()], "first request")


class MigrationStateTests(TestCase):
    """The migrations match the models, so a dropped field always ships with its migration."""

    def test_models_have_no_unmigrated_changes(self) -> None:
        """`makemigrations --check` finds nothing to write."""
        out = StringIO()
        call_command("makemigrations", "ac_manager", "--check", "--dry-run", stdout=out)
        self.assertIn("No changes detected", out.getvalue())


class SwitchFieldMigrationTests(TransactionTestCase):
    """Migration 0003 drops the switch columns from a database that already holds units and logs."""

    BEFORE: list[tuple[str, str]] = [("ac_manager", "0002_acunit_cn105_connected")]
    AFTER: list[tuple[str, str]] = [("ac_manager", "0003_remove_acunit_button_fields")]

    def setUp(self) -> None:
        """Bring the test database back to the newest migration afterwards."""
        self.addCleanup(call_command, "migrate", "ac_manager", verbosity=0)

    def columns(self) -> set[str]:
        """Return the column names of the unit table.

        Returns:
            Column names.

        """
        with connection.cursor() as cursor:
            return {col.name for col in connection.introspection.get_table_description(cursor, "ac_manager_acunit")}

    def test_forward_migration_keeps_rows_and_drops_the_columns(self) -> None:
        """A 0.1.2 database with a unit, its press count and a log row migrates; every other value is kept."""
        executor: MigrationExecutor = MigrationExecutor(connection)
        executor.migrate(self.BEFORE)
        self.assertTrue({"button_gpio", "button_press_count"} <= self.columns())
        old_apps: Any = executor.loader.project_state(self.BEFORE).apps
        old_unit: Any = old_apps.get_model("ac_manager", "ACUnit").objects.create(
            slug="den",
            name="Den",
            host="192.0.2.40",
            led_gpio=17,
            button_gpio=27,
            button_press_count=5,
            power="ON",
            target_temp=23.5,
            cn105_connected=True,
        )
        old_apps.get_model("ac_manager", "CommandLog").objects.create(
            unit=old_unit, source="button (GPIO27)", summary="Tactile switch toggled power -> ON", success=True
        )

        executor = MigrationExecutor(connection)
        executor.migrate(self.AFTER)
        self.assertEqual(self.columns() & {"button_gpio", "button_press_count"}, set())
        new_apps: Any = executor.loader.project_state(self.AFTER).apps
        unit: Any = new_apps.get_model("ac_manager", "ACUnit").objects.get(slug="den")
        self.assertEqual(
            (unit.name, unit.host, unit.led_gpio, unit.power, unit.target_temp, unit.cn105_connected),
            ("Den", "192.0.2.40", 17, "ON", 23.5, True),
        )
        # Old log rows are history and stay as they were written.
        log: Any = new_apps.get_model("ac_manager", "CommandLog").objects.get(unit=unit)
        self.assertEqual(log.source, "button (GPIO27)")


class SetpointStepMigrationTests(TransactionTestCase):
    """Migration 0004 adds the setpoint step, and the version before it still works on the migrated database."""

    BEFORE: list[tuple[str, str]] = [("ac_manager", "0003_remove_acunit_button_fields")]
    AFTER: list[tuple[str, str]] = [("ac_manager", "0004_acunit_target_temp_step")]

    def setUp(self) -> None:
        """Bring the test database back to the newest migration afterwards."""
        self.addCleanup(call_command, "migrate", "ac_manager", verbosity=0)

    def test_old_rows_and_rows_added_by_the_older_version_step_half_a_degree(self) -> None:
        """A stored unit and one the older version adds after the migration both get 0.5."""
        executor: MigrationExecutor = MigrationExecutor(connection)
        executor.migrate(self.BEFORE)
        older: Any = executor.loader.project_state(self.BEFORE).apps.get_model("ac_manager", "ACUnit")
        older.objects.create(slug="den", name="Den", target_temp=23.5)

        MigrationExecutor(connection).migrate(self.AFTER)
        older.objects.create(slug="attic", name="Attic", target_temp=19.0)
        self.assertEqual(
            list(ACUnit.objects.order_by("slug").values_list("slug", "target_temp", "target_temp_step")),
            [("attic", 19.0, 0.5), ("den", 23.5, 0.5)],
        )
