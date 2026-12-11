"""Management command to sync `units.yaml` and `schedules.yaml` from `AC_CONTROL_HOME`."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from ac_control.ac_manager.config_loader import get_home_config_metadata, require_home_config, sync_from_home_config


class Command(BaseCommand):
    """Synchronize `units.yaml` and `schedules.yaml` from `AC_CONTROL_HOME` into SQLite."""

    help = (
        "Synchronize units.yaml and schedules.yaml from AC_CONTROL_HOME into SQLite. Units missing from "
        "units.yaml are disabled and schedules missing from schedules.yaml are deleted."
    )

    def handle(self, *args: Any, **options: Any) -> None:
        """Execute the home config synchronization command.

        Each sync note is printed once on stdout (the loader does not log it); `ac-control-webui`
        runs this command at start-up, so under systemd the notes reach the journal from here.

        Args:
            *args: Positional arguments.
            **options: Command options.

        Raises:
            CommandError: If `units.yaml` is missing or a YAML file is invalid.

        """
        require_home_config()
        meta = get_home_config_metadata()
        counts = sync_from_home_config()
        for note in counts["notes"]:
            self.stdout.write(self.style.WARNING(note))
        self.stdout.write(
            self.style.SUCCESS(
                f"Synced {counts['units']} units and {counts['schedules']} schedules from {meta['config_dir']} "
                f"({counts['units_created']} units added, {counts['units_disabled']} disabled; "
                f"{counts['schedules_created']} schedules added, {counts['schedules_deleted']} removed)"
            )
        )
