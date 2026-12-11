"""Django application configuration for `ac_manager`."""

from __future__ import annotations

from typing import Any

from django.apps import AppConfig
from django.conf import settings
from django.core import checks


def check_home_database(app_configs: Any = None, **kwargs: Any) -> list[checks.CheckMessage]:
    """Warn when no `ac-control-home` was found and the database is only kept in memory.

    Args:
        app_configs: App configurations being checked (unused).
        **kwargs: Additional check keyword arguments.

    Returns:
        A warning when `SQLITE_DB_PATH` resolved to nothing, otherwise an empty list.

    """
    if getattr(settings, "SQLITE_DB_PATH", True) is not None:
        return []
    return [
        checks.Warning(
            f"No units.yaml found in AC_CONTROL_HOME ({settings.AC_CONTROL_HOME}); "
            "using a temporary in-memory database.",
            hint="Run ac-control-manage inside your ac-control-home checkout or set AC_CONTROL_HOME.",
            id="ac_manager.W001",
        )
    ]


class AcManagerConfig(AppConfig):
    """Configuration class for the Mitsubishi AC Manager Django app."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "ac_control.ac_manager"
    # Keep short app label so database table names and migrations stay unchanged.
    label = "ac_manager"
    verbose_name = "Mitsubishi AC Manager"

    def ready(self) -> None:
        """Register the home-directory system check."""
        checks.register(check_home_database)
