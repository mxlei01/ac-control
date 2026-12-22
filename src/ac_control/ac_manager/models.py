"""SQLite database models for Mitsubishi AC control.

Designed for single-worker operation with zero concurrent write contention.
"""

from __future__ import annotations

from typing import Any, Dict

from django.db import models

DEFAULT_TARGET_TEMP_STEP: float = 0.5


class ACUnit(models.Model):
    """Represents a Mitsubishi Electric AC unit controlled via a Raspberry Pi Zero 2 W node."""

    slug = models.SlugField(max_length=64, unique=True)
    name = models.CharField(max_length=120)
    room = models.CharField(max_length=120, blank=True, default="")
    model_name = models.CharField(max_length=120, blank=True, default="Mitsubishi CN105")

    host = models.CharField(max_length=255, default="127.0.0.1")
    port = models.PositiveIntegerField(default=8081)
    serial_port = models.CharField(max_length=120, default="/dev/serial0")
    led_gpio = models.PositiveIntegerField(default=17)
    enabled = models.BooleanField(default=True)

    power = models.CharField(max_length=8, default="OFF")
    mode = models.CharField(max_length=16, default="COOL")
    target_temp = models.FloatField(default=22.0)
    # Setpoint step in C the indoor unit can hold (0.5 or 1.0), as its agent reports it. The database default lets
    # an older version, which does not know the column, go on adding units.
    target_temp_step = models.FloatField(default=DEFAULT_TARGET_TEMP_STEP, db_default=DEFAULT_TARGET_TEMP_STEP)
    room_temp = models.FloatField(default=24.0)
    fan_speed = models.CharField(max_length=16, default="AUTO")
    vane = models.CharField(max_length=16, default="AUTO")
    wide_vane = models.CharField(max_length=16, default="|")
    operating = models.BooleanField(default=False)

    is_online = models.BooleanField(default=False)
    # Agent's report that the indoor unit answers on CN105; is_online only means the agent's HTTP answered.
    cn105_connected = models.BooleanField(default=False)
    mock_mode = models.BooleanField(default=False)
    led_state = models.BooleanField(default=False)
    # Version of the agent files on the Pi's disk (the agent's `agent_version`/`installed_version`).
    agent_version = models.CharField(max_length=32, blank=True, default="")
    # Version of the code the agent process loaded; differs from agent_version until it restarts. Empty if unknown.
    running_version = models.CharField(max_length=32, blank=True, default="")
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True, default="")

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        """Model ordering metadata."""

        ordering = ["room", "name"]

    def __str__(self) -> str:
        """Return human-readable unit label and network endpoint.

        Returns:
            Formatted unit display string.

        """
        return f"{self.name} ({self.host}:{self.port})"

    @property
    def target_temp_f(self) -> float:
        """Convert target temperature from Celsius to Fahrenheit.

        Returns:
            Target temperature in degrees Fahrenheit.

        """
        return round(self.target_temp * 9.0 / 5.0 + 32.0, 1)

    @property
    def room_temp_f(self) -> float:
        """Convert indoor sensor temperature from Celsius to Fahrenheit.

        Returns:
            Room temperature in degrees Fahrenheit.

        """
        return round(self.room_temp * 9.0 / 5.0 + 32.0, 1)

    def to_dict(self) -> Dict[str, Any]:
        """Serialize the `ACUnit` row to a JSON-compatible dictionary.

        Returns:
            Dictionary containing unit configuration, AC state, GPIO telemetry, and SSH/OTA info.

        """
        return {
            "id": self.id,
            "slug": self.slug,
            "name": self.name,
            "room": self.room,
            "model_name": self.model_name,
            "host": self.host,
            "port": self.port,
            "ssh_command": f"ssh pi@{self.host}",
            "serial_port": self.serial_port,
            "led_gpio": self.led_gpio,
            "enabled": self.enabled,
            "power": self.power,
            "mode": self.mode,
            "target_temp": self.target_temp,
            "target_temp_f": self.target_temp_f,
            "target_temp_step": self.target_temp_step,
            "room_temp": self.room_temp,
            "room_temp_f": self.room_temp_f,
            "fan_speed": self.fan_speed,
            "vane": self.vane,
            "wide_vane": self.wide_vane,
            "operating": self.operating,
            "is_online": self.is_online,
            "cn105_connected": self.cn105_connected,
            "mock_mode": self.mock_mode,
            "led_state": self.led_state,
            "agent_version": self.agent_version,
            "running_version": self.running_version,
            "last_synced_at": self.last_synced_at.isoformat() if self.last_synced_at else None,
            "last_error": self.last_error,
        }


class ACSchedule(models.Model):
    """Scheduled AC action loaded from `ac-control-home/schedules.yaml` or created in UI."""

    name = models.CharField(max_length=120)
    unit = models.ForeignKey(ACUnit, on_delete=models.CASCADE, related_name="schedules")
    time_of_day = models.CharField(max_length=5, help_text="24-hour HH:MM")
    days_csv = models.CharField(
        max_length=64,
        default="mon,tue,wed,thu,fri,sat,sun",
        help_text="Comma-separated days of week",
    )
    enabled = models.BooleanField(default=True)

    power = models.CharField(max_length=8, default="ON")
    mode = models.CharField(max_length=16, blank=True, default="")
    target_temp = models.FloatField(null=True, blank=True)
    fan_speed = models.CharField(max_length=16, blank=True, default="")
    vane = models.CharField(max_length=16, blank=True, default="")

    last_triggered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        """Model ordering metadata."""

        ordering = ["time_of_day", "name"]

    def __str__(self) -> str:
        """Return schedule name, target unit, and time of day.

        Returns:
            Formatted schedule display string.

        """
        return f"{self.name} ({self.unit.name} @ {self.time_of_day})"

    def to_dict(self) -> Dict[str, Any]:
        """Serialize the schedule rule to a JSON-compatible dictionary.

        Returns:
            Dictionary describing the schedule rule.

        """
        return {
            "id": self.id,
            "name": self.name,
            "unit_slug": self.unit.slug,
            "unit_name": self.unit.name,
            "time_of_day": self.time_of_day,
            "days": [d.strip() for d in self.days_csv.split(",") if d.strip()],
            "enabled": self.enabled,
            "power": self.power,
            "mode": self.mode,
            "target_temp": self.target_temp,
            "fan_speed": self.fan_speed,
            "vane": self.vane,
        }


class CommandLog(models.Model):
    """Audit trail of commands sent to Mitsubishi AC units."""

    unit = models.ForeignKey(ACUnit, on_delete=models.CASCADE, related_name="logs")
    source = models.CharField(max_length=64, default="webui")
    summary = models.CharField(max_length=255)
    success = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        """Model ordering metadata."""

        ordering = ["-created_at"]

    def to_dict(self) -> Dict[str, Any]:
        """Serialize the command log entry to a JSON-compatible dictionary.

        Returns:
            Dictionary describing the command event.

        """
        return {
            "id": self.id,
            "unit_slug": self.unit.slug,
            "unit_name": self.unit.name,
            "source": self.source,
            "summary": self.summary,
            "success": self.success,
            "created_at": self.created_at.isoformat(),
        }
