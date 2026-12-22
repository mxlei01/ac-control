"""Management command to push Over-The-Air (OTA) `rpi_agent` updates to Raspberry Pi Zero 2 W nodes."""

from __future__ import annotations

from typing import Any, Callable

from django.core.management.base import BaseCommand, CommandError, CommandParser

from ac_control.ac_manager.client import describe_restart, push_unit_ota_update
from ac_control.ac_manager.config_loader import require_home_config
from ac_control.ac_manager.models import ACUnit


class Command(BaseCommand):
    """Push local `rpi_agent/*.py` modules Over-The-Air (OTA) to Raspberry Pi Zero 2 W nodes."""

    help = "Push local rpi_agent/*.py modules Over-The-Air (OTA) to one or all Raspberry Pi Zero 2 W nodes."

    def add_arguments(self, parser: CommandParser) -> None:
        """Register optional `--unit` filter argument.

        Args:
            parser: Django management command argument parser.

        """
        parser.add_argument(
            "--unit",
            default="",
            help="Optional unit slug to update (updates all enabled units if omitted).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Execute the OTA push across matching `ACUnit` rows.

        Args:
            *args: Positional arguments.
            **options: Parsed command options.

        Raises:
            CommandError: If `units.yaml` is missing, the unit is unknown, or any push fails.

        """
        require_home_config()
        target_slug: str = str(options.get("unit", "")).strip()
        qs = ACUnit.objects.filter(enabled=True)
        if target_slug:
            qs = qs.filter(slug=target_slug)
            if not qs.exists():
                raise CommandError(f"No enabled AC unit found with slug '{target_slug}'.")

        failures: int = 0
        for unit in qs:
            res = push_unit_ota_update(unit, restart=True)
            if res.get("ok"):
                # An agent that already has every file as sent installs none of them.
                known: str = " already installed" if res.get("updated_files") == [] else ""
                line: str = (
                    f"[{unit.slug}] OTA update OK -> version {res.get('new_version')}{known} "
                    f"({unit.host}:{unit.port}); "
                    f"{describe_restart(res)}"
                )
                # A skipped restart leaves the old code running, so it is a warning, not a failure.
                style: Callable[[str], str] = (
                    self.style.SUCCESS if res.get("restarting") is True else self.style.WARNING
                )
                self.stdout.write(style(line))
            else:
                failures += 1
                self.stdout.write(self.style.ERROR(f"[{unit.slug}] OTA update FAILED: {res.get('error')}"))

        if failures:
            raise CommandError(f"OTA update failed for {failures} unit(s).")
