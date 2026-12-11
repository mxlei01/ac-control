"""Management command to poll all enabled Raspberry Pi Zero 2 W CN105 nodes."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from ac_control.ac_manager.client import fetch_units_state
from ac_control.ac_manager.config_loader import require_home_config
from ac_control.ac_manager.models import ACUnit


class Command(BaseCommand):
    """Poll all enabled Raspberry Pi Zero 2 W CN105 nodes and update SQLite state."""

    help = "Poll all enabled Raspberry Pi Zero 2 W CN105 nodes and update SQLite state."

    def handle(self, *args: Any, **options: Any) -> None:
        """Execute the unit status polling command.

        The agents are asked at once (`fetch_units_state`); the results are stored and printed in the
        units' order. The results are printed by the poll's deadline, but the command exits only once
        every call it started has ended: an agent that stays silent or sends its reply a byte at a time
        can keep it running after its last line.

        Args:
            *args: Positional arguments.
            **options: Command options.

        Raises:
            CommandError: If `units.yaml` is missing from `AC_CONTROL_HOME`.

        """
        require_home_config()
        for updated in fetch_units_state(list(ACUnit.objects.filter(enabled=True)), refresh=True):
            if not updated.is_online:
                status = f"OFFLINE ({updated.last_error})"
            elif updated.mock_mode:
                status = "ONLINE (simulated)"
            elif updated.cn105_connected:
                # A note here names readings the indoor unit did not answer while the link stayed up.
                status = (
                    f"ONLINE (CN105 link up; {updated.last_error})" if updated.last_error else "ONLINE (CN105 link up)"
                )
            else:
                status = f"ONLINE (agent reachable, CN105 not answering: {updated.last_error})"
            self.stdout.write(
                f"[{updated.slug}] {status} | Power={updated.power} Mode={updated.mode} "
                f"Target={updated.target_temp}C Room={updated.room_temp}C"
            )
