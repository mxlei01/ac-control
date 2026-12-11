"""External home configuration loader (`ac-control-home`).

Reads `units.yaml` and `schedules.yaml` from `settings.AC_CONTROL_HOME` with PyYAML (a
dependency of the `[webui]` extra) and synchronizes them into the SQLite database.

The YAML files are the source of truth: units missing from `units.yaml` are disabled (their
command logs are kept) and schedules missing from `schedules.yaml` are deleted. Nothing is
pruned when a file is missing, cannot be parsed, or lacks its top-level key; an empty key
(`units:` with no entries) means an empty list. Invalid values raise `CommandError` naming
the file, the entry and the field, and nothing is written in that case.
"""

from __future__ import annotations

import logging
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from django.conf import settings
from django.core.management.base import CommandError
from django.db import transaction

from ac_control.ac_manager.models import ACSchedule, ACUnit
from ac_control.rpi_agent.cn105 import FAN_MAP, MODE_MAP, POWER_MAP, VANE_MAP, WIDE_VANE_MAP

logger: logging.Logger = logging.getLogger(__name__)

MIN_POLL_INTERVAL_SECONDS: int = 5
DEFAULT_POLL_INTERVAL_SECONDS: int = 15
WEEKDAYS: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SCHEDULE_ACTION_FIELDS: tuple[str, ...] = ("power", "mode", "target_temp", "fan_speed", "vane")
# Unit keys older home files may still carry; they are accepted and named in a sync note.
OBSOLETE_UNIT_KEYS: Dict[str, str] = {"button_gpio": "the design has no physical switch"}
SLUG_PATTERN: re.Pattern[str] = re.compile(r"^[-a-zA-Z0-9_]+$")
TIME_PATTERN: re.Pattern[str] = re.compile(r"^(\d{1,2}):(\d{2})$")


class _EntryContext:
    """Names one YAML list entry so validation errors point at the file, entry and field."""

    def __init__(self, path: Path, index: int) -> None:
        """Remember where the entry lives.

        Args:
            path: YAML file containing the entry.
            index: Zero-based position of the entry in its list.

        """
        self.path: Path = path
        self.index: int = index
        self.label: str = ""

    def error(self, field: str, problem: str) -> CommandError:
        """Build a `CommandError` for a bad field of this entry.

        Args:
            field: Field name, dotted for nested fields (`action.power`).
            problem: What is wrong with it.

        Returns:
            Error naming the file, the entry and the field.

        """
        return CommandError(f"{self.path}: {self._where()}: '{field}' {problem}")

    def note(self, field: str, problem: str) -> str:
        """Describe a field of this entry that is accepted but worth a warning.

        Args:
            field: Field name.
            problem: What is wrong with it.

        Returns:
            Text naming the file, the entry and the field.

        """
        return f"{self.path}: {self._where()}: '{field}' {problem}"

    def entry_error(self, problem: str) -> CommandError:
        """Build a `CommandError` for an entry that is not a mapping.

        Args:
            problem: What is wrong with the entry.

        Returns:
            Error naming the file and the entry.

        """
        return CommandError(f"{self.path}: {self._where()}: {problem}")

    def _where(self) -> str:
        """Describe the entry position and label.

        Returns:
            Text such as `entry 2 ('living-room')`.

        """
        where: str = f"entry {self.index + 1}"
        if self.label:
            where += f" ({self.label!r})"
        return where


def load_yaml_file(path: Path) -> Dict[str, Any]:
    """Load a YAML file whose top level is a mapping.

    Args:
        path: Path to the YAML configuration file.

    Returns:
        Parsed top-level dictionary, or an empty dictionary if the file is missing or its
        top level is not a mapping.

    Raises:
        yaml.YAMLError: If the file is not valid YAML.

    """
    if not path.is_file():
        return {}
    data: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def require_home_config() -> Path:
    """Return the active home directory after checking that it contains `units.yaml`.

    Returns:
        The `AC_CONTROL_HOME` directory.

    Raises:
        CommandError: If `units.yaml` is missing, which usually means the command was run
            outside the `ac-control-home` checkout.

    """
    home_dir: Path = Path(settings.AC_CONTROL_HOME)
    if not (home_dir / "units.yaml").is_file():
        raise CommandError(
            f"No units.yaml found in {home_dir}. Run this inside your ac-control-home checkout "
            "or set AC_CONTROL_HOME to it."
        )
    return home_dir


def get_home_config_metadata() -> Dict[str, Any]:
    """Return metadata about the active `AC_CONTROL_HOME` directory and global settings.

    Bad or missing values fall back to defaults so the dashboard keeps working while the
    file is being edited.

    Returns:
        Dictionary with `config_dir`, `home_name`, `display_temp_unit`, and `poll_interval_seconds`
        (at least `MIN_POLL_INTERVAL_SECONDS`).

    """
    home_dir: Path = Path(settings.AC_CONTROL_HOME)
    try:
        units_data: Dict[str, Any] = load_yaml_file(home_dir / "units.yaml")
    except (yaml.YAMLError, OSError, UnicodeDecodeError) as exc:
        logger.warning("Cannot read %s: %s", home_dir / "units.yaml", exc)
        units_data = {}
    raw_settings: Any = units_data.get("settings")
    cfg: Dict[str, Any] = raw_settings if isinstance(raw_settings, dict) else {}

    home_name: Any = cfg.get("home_name")
    if not isinstance(home_name, str) or not home_name.strip():
        home_name = "Mitsubishi AC Control"

    temp_unit: str = str(cfg.get("display_temp_unit") or settings.DISPLAY_TEMP_UNIT).strip().upper()
    if temp_unit not in ("C", "F"):
        temp_unit = "C"

    interval: Any = cfg.get("poll_interval_seconds", DEFAULT_POLL_INTERVAL_SECONDS)
    if isinstance(interval, bool) or not isinstance(interval, (int, float)) or not math.isfinite(interval):
        interval = DEFAULT_POLL_INTERVAL_SECONDS
    return {
        "config_dir": str(home_dir),
        "home_name": home_name.strip(),
        "display_temp_unit": temp_unit,
        "poll_interval_seconds": max(MIN_POLL_INTERVAL_SECONDS, int(interval)),
    }


def _load_section(path: Path, key: str, notes: List[str]) -> Optional[List[Any]]:
    """Read the list under `key` from a YAML file.

    Args:
        path: YAML file to read.
        key: Top-level key holding the list (`units` or `schedules`).
        notes: Collects a message whenever the section is skipped.

    Returns:
        The entries, an empty list for an empty key, or `None` when the file is missing or
        lacks the key, in which case nothing may be synced or pruned for this section.

    Raises:
        CommandError: If the file cannot be read or parsed, or the key holds no list.

    """
    if not path.is_file():
        notes.append(f"{path} not found; {key} left unchanged")
        return None
    try:
        document: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise CommandError(f"{path}: cannot be parsed as YAML: {exc}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise CommandError(f"{path}: cannot be read: {exc}") from exc
    if document is None or (isinstance(document, dict) and key not in document):
        notes.append(f"{path} has no '{key}:' key; {key} left unchanged")
        return None
    if not isinstance(document, dict):
        raise CommandError(f"{path}: the top level must be a mapping with a '{key}:' key")
    section: Any = document[key]
    if section is None:
        return []
    if not isinstance(section, list):
        raise CommandError(f"{path}: '{key}' must be a list of entries, each starting with '- '")
    return section


def _text(ctx: _EntryContext, field: str, value: Any, default: str, max_length: int) -> str:
    """Validate an optional text field.

    Args:
        ctx: Entry being validated.
        field: Field name for error messages.
        value: Raw YAML value.
        default: Value used when the field is absent or empty.
        max_length: Longest accepted value.

    Returns:
        Stripped text, or `default`.

    Raises:
        CommandError: If the value is not text or is too long.

    """
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ctx.error(field, "must be text; quote it")
    text: str = str(value).strip()
    if len(text) > max_length:
        raise ctx.error(field, f"must be at most {max_length} characters")
    return text or default


def _required_text(ctx: _EntryContext, field: str, value: Any, max_length: int) -> str:
    """Validate a required text field.

    Args:
        ctx: Entry being validated.
        field: Field name for error messages.
        value: Raw YAML value.
        max_length: Longest accepted value.

    Returns:
        Stripped, non-empty text.

    Raises:
        CommandError: If the value is missing, empty, not text or too long.

    """
    text: str = _text(ctx, field, value, "", max_length)
    if not text:
        raise ctx.error(field, "is required")
    return text


def _integer(ctx: _EntryContext, field: str, value: Any, default: int, minimum: int, maximum: int) -> int:
    """Validate an optional whole-number field.

    Args:
        ctx: Entry being validated.
        field: Field name for error messages.
        value: Raw YAML value.
        default: Value used when the field is absent.
        minimum: Smallest accepted value.
        maximum: Largest accepted value.

    Returns:
        The number.

    Raises:
        CommandError: If the value is not a whole number in range.

    """
    if value is None:
        return default
    number: int
    if isinstance(value, int) and not isinstance(value, bool):
        number = value
    elif isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        # isascii() too: digits such as "²" pass isdigit() but int() rejects them.
        number = int(value.strip())
    else:
        raise ctx.error(field, f"must be a whole number from {minimum} to {maximum}")
    if not minimum <= number <= maximum:
        raise ctx.error(field, f"must be a whole number from {minimum} to {maximum}")
    return number


def _flag(ctx: _EntryContext, field: str, value: Any, default: bool) -> bool:
    """Validate an optional `true`/`false` field.

    Args:
        ctx: Entry being validated.
        field: Field name for error messages.
        value: Raw YAML value.
        default: Value used when the field is absent.

    Returns:
        The flag.

    Raises:
        CommandError: If the value is not a YAML boolean (a quoted "false" would read as true).

    """
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ctx.error(field, "must be true or false (unquoted)")
    return value


def _choice(ctx: _EntryContext, field: str, value: Any, allowed: Dict[str, int]) -> str:
    """Validate an optional CN105 setting against its protocol map.

    Args:
        ctx: Entry being validated.
        field: Field name for error messages.
        value: Raw YAML value; whole numbers are accepted for numeric fan and vane steps.
        allowed: CN105 protocol map whose keys are the accepted values.

    Returns:
        Upper-case value, or an empty string when absent.

    Raises:
        CommandError: If the value is not one of the protocol values.

    """
    if value is None or value == "":
        return ""
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    choice: str = value.strip().upper() if isinstance(value, str) else ""
    if choice not in allowed:
        raise ctx.error(field, f'must be one of {", ".join(allowed)} (quote values such as "|")')
    return choice


def _power(ctx: _EntryContext, field: str, value: Any, default: str) -> str:
    """Validate a power value, mapping YAML 1.1 booleans from unquoted ON/OFF.

    Args:
        ctx: Entry being validated.
        field: Field name for error messages.
        value: Raw YAML value (`ON`/`OFF`; unquoted they load as `True`/`False`).
        default: Value used when the field is absent.

    Returns:
        `ON` or `OFF`.

    Raises:
        CommandError: If the value is not a power state.

    """
    if value is None:
        return default
    if isinstance(value, bool):
        return "ON" if value else "OFF"
    return _choice(ctx, field, value, POWER_MAP) or default


def _temperature(ctx: _EntryContext, field: str, value: Any) -> Optional[float]:
    """Validate an optional temperature in degrees Celsius.

    Args:
        ctx: Entry being validated.
        field: Field name for error messages.
        value: Raw YAML value.

    Returns:
        The temperature, or `None` when absent. The agent clamps it to 16-31 C.

    Raises:
        CommandError: If the value is not a finite number.

    """
    if value is None:
        return None
    try:
        if isinstance(value, bool):
            raise ValueError("boolean")
        number: float = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ctx.error(field, "must be a number of degrees Celsius") from exc
    if not math.isfinite(number):
        raise ctx.error(field, "must be a finite number of degrees Celsius")
    return number


def _time_of_day(ctx: _EntryContext, value: Any) -> str:
    """Validate a schedule time.

    Args:
        ctx: Entry being validated.
        value: Raw YAML value.

    Returns:
        Zero-padded `HH:MM`.

    Raises:
        CommandError: If the time is missing, unquoted (YAML reads 22:30 as 1350) or invalid.

    """
    if isinstance(value, int) and not isinstance(value, bool):
        raise ctx.error("time", 'must be quoted, e.g. time: "22:30" (unquoted, YAML reads it as a number)')
    if not isinstance(value, str):
        raise ctx.error("time", 'is required as quoted 24-hour "HH:MM"')
    match: re.Match[str] | None = TIME_PATTERN.match(value.strip())
    if match is None or int(match.group(1)) > 23 or int(match.group(2)) > 59:
        raise ctx.error("time", f'must be a 24-hour "HH:MM" time, not {value!r}')
    return f"{int(match.group(1)):02d}:{match.group(2)}"


def _days(ctx: _EntryContext, value: Any) -> str:
    """Validate the weekdays a schedule applies to.

    Args:
        ctx: Entry being validated.
        value: Raw YAML value (a list, or a comma-separated string).

    Returns:
        Comma-separated lower-case weekday abbreviations.

    Raises:
        CommandError: If a day is not one of `mon`..`sun` or no day is given.

    """
    if value is None:
        return ",".join(WEEKDAYS)
    items: List[Any] = value.split(",") if isinstance(value, str) else value if isinstance(value, list) else [value]
    days: List[str] = []
    for item in items:
        day: str = item.strip().lower() if isinstance(item, str) else ""
        if day not in WEEKDAYS:
            raise ctx.error("days", f"must list days from {', '.join(WEEKDAYS)}, not {item!r}")
        if day not in days:
            days.append(day)
    if not days:
        raise ctx.error("days", "must list at least one day")
    return ",".join(days)


def _parse_units(entries: List[Any], path: Path, notes: List[str]) -> List[Dict[str, Any]]:
    """Validate every entry of `units.yaml`.

    Args:
        entries: Raw list under the `units` key.
        path: File the entries came from.
        notes: Collects a message for each obsolete key, which is otherwise ignored.

    Returns:
        One dictionary per unit with `slug`, `config` (synced on every run) and `initial_state`
        (cached AC state used only when the unit is first created).

    Raises:
        CommandError: If an entry or one of its fields is invalid, or a slug repeats.

    """
    parsed: List[Dict[str, Any]] = []
    seen: Dict[str, int] = {}
    for index, item in enumerate(entries):
        ctx: _EntryContext = _EntryContext(path, index)
        if not isinstance(item, dict):
            raise ctx.entry_error("must be a mapping of fields such as slug: and host:")
        slug: str = _required_text(ctx, "slug", item.get("slug"), 64)
        if not SLUG_PATTERN.match(slug):
            raise ctx.error("slug", f"may only contain letters, digits, '-' and '_', not {slug!r}")
        ctx.label = slug
        if slug in seen:
            raise ctx.error("slug", f"repeats entry {seen[slug] + 1}")
        seen[slug] = index

        host: str = _text(ctx, "host", item.get("host"), "127.0.0.1", 255)
        if any(ch.isspace() or ch == "/" for ch in host):
            raise ctx.error("host", f"must be a hostname or IP address without scheme or path, not {host!r}")
        raw_defaults: Any = item.get("defaults")
        if raw_defaults is not None and not isinstance(raw_defaults, dict):
            raise ctx.error("defaults", "must be a mapping")
        defaults_cfg: Dict[str, Any] = raw_defaults or {}
        target_temp: Optional[float] = _temperature(ctx, "defaults.target_temp", defaults_cfg.get("target_temp"))
        for key, reason in OBSOLETE_UNIT_KEYS.items():
            if key in item:
                notes.append(ctx.note(key, f"is no longer used ({reason}) and is ignored; remove it"))

        parsed.append(
            {
                "slug": slug,
                "config": {
                    "name": _text(ctx, "name", item.get("name"), slug, 120),
                    "room": _text(ctx, "room", item.get("room"), "", 120),
                    "model_name": _text(ctx, "model", item.get("model"), "Mitsubishi CN105", 120),
                    "host": host,
                    "port": _integer(ctx, "port", item.get("port"), 8081, 1, 65535),
                    "serial_port": _text(ctx, "serial_port", item.get("serial_port"), "/dev/serial0", 120),
                    "led_gpio": _integer(ctx, "led_gpio", item.get("led_gpio"), 17, 0, 27),
                    "enabled": _flag(ctx, "enabled", item.get("enabled"), True),
                },
                "initial_state": {
                    "mode": _choice(ctx, "defaults.mode", defaults_cfg.get("mode"), MODE_MAP) or "COOL",
                    "target_temp": 22.0 if target_temp is None else target_temp,
                    "fan_speed": _choice(ctx, "defaults.fan_speed", defaults_cfg.get("fan_speed"), FAN_MAP) or "AUTO",
                    "vane": _choice(ctx, "defaults.vane", defaults_cfg.get("vane"), VANE_MAP) or "AUTO",
                    "wide_vane": _choice(ctx, "defaults.wide_vane", defaults_cfg.get("wide_vane"), WIDE_VANE_MAP)
                    or "|",
                },
            }
        )
    return parsed


def _parse_schedules(entries: List[Any], path: Path, unit_slugs: Optional[set[str]]) -> List[Dict[str, Any]]:
    """Validate every entry of `schedules.yaml`.

    Args:
        entries: Raw list under the `schedules` key.
        path: File the entries came from.
        unit_slugs: Slugs defined in `units.yaml`, or `None` when that file was skipped.

    Returns:
        One dictionary per schedule with `name`, `unit_slug` and the model `fields`.

    Raises:
        CommandError: If an entry or one of its fields is invalid, or a name repeats for a unit.

    """
    parsed: List[Dict[str, Any]] = []
    seen: Dict[tuple[str, str], int] = {}
    for index, item in enumerate(entries):
        ctx: _EntryContext = _EntryContext(path, index)
        if not isinstance(item, dict):
            raise ctx.entry_error("must be a mapping of fields such as name: and time:")
        name: str = _required_text(ctx, "name", item.get("name"), 120)
        ctx.label = name
        unit_slug: str = _required_text(ctx, "unit_slug", item.get("unit_slug"), 64)
        if unit_slugs is not None and unit_slug not in unit_slugs:
            raise ctx.error("unit_slug", f"names {unit_slug!r}, which is not defined in units.yaml")
        if (name, unit_slug) in seen:
            raise ctx.error("name", f"repeats entry {seen[(name, unit_slug)] + 1} for the same unit")
        seen[(name, unit_slug)] = index

        action: Any = item.get("action")
        if action is None:
            action = {}
        if not isinstance(action, dict):
            raise ctx.error("action", 'must be a mapping such as action: {power: "OFF"}')
        for action_key in action:
            if action_key not in SCHEDULE_ACTION_FIELDS:
                raise ctx.error(
                    f"action.{action_key}",
                    f"is not supported in schedules (allowed: {', '.join(SCHEDULE_ACTION_FIELDS)})",
                )

        parsed.append(
            {
                "name": name,
                "unit_slug": unit_slug,
                "fields": {
                    "time_of_day": _time_of_day(ctx, item.get("time")),
                    "days_csv": _days(ctx, item.get("days")),
                    "enabled": _flag(ctx, "enabled", item.get("enabled"), True),
                    "power": _power(ctx, "action.power", action.get("power"), "ON"),
                    "mode": _choice(ctx, "action.mode", action.get("mode"), MODE_MAP),
                    "target_temp": _temperature(ctx, "action.target_temp", action.get("target_temp")),
                    "fan_speed": _choice(ctx, "action.fan_speed", action.get("fan_speed"), FAN_MAP),
                    "vane": _choice(ctx, "action.vane", action.get("vane"), VANE_MAP),
                },
            }
        )
    return parsed


def sync_from_home_config() -> Dict[str, Any]:
    """Synchronize `units.yaml` and `schedules.yaml` from `AC_CONTROL_HOME` into SQLite.

    Both files are validated before anything is written, and all writes happen in one
    transaction, so a bad file leaves the database exactly as it was. The notes are returned,
    not logged: the caller shows them once (the `sync_home_config` command prints them, the
    WebUI views log them).

    Returns:
        Dictionary with the number of `units` and `schedules` defined in the files, the
        `units_created`, `units_disabled`, `schedules_created` and `schedules_deleted` counts,
        and `notes` listing any file that was skipped and any obsolete unit key that was ignored.

    Raises:
        CommandError: If a file cannot be parsed or holds an invalid entry.

    """
    home_dir: Path = Path(settings.AC_CONTROL_HOME)
    units_path: Path = home_dir / "units.yaml"
    schedules_path: Path = home_dir / "schedules.yaml"
    notes: List[str] = []

    unit_entries: Optional[List[Any]] = _load_section(units_path, "units", notes)
    schedule_entries: Optional[List[Any]] = _load_section(schedules_path, "schedules", notes)
    units: Optional[List[Dict[str, Any]]] = (
        None if unit_entries is None else _parse_units(unit_entries, units_path, notes)
    )
    unit_slugs: Optional[set[str]] = None if units is None else {spec["slug"] for spec in units}
    schedules: Optional[List[Dict[str, Any]]] = (
        None if schedule_entries is None else _parse_schedules(schedule_entries, schedules_path, unit_slugs)
    )

    result: Dict[str, Any] = {
        "units": 0,
        "units_created": 0,
        "units_disabled": 0,
        "schedules": 0,
        "schedules_created": 0,
        "schedules_deleted": 0,
        "notes": notes,
    }
    with transaction.atomic():
        if units is not None:
            for spec in units:
                _, created = ACUnit.objects.update_or_create(
                    slug=spec["slug"],
                    defaults=spec["config"],
                    create_defaults={**spec["config"], **spec["initial_state"]},
                )
                result["units_created"] += int(created)
            result["units"] = len(units)
            # Disable rather than delete: deleting would cascade to the unit's command logs.
            result["units_disabled"] = (
                ACUnit.objects.filter(enabled=True).exclude(slug__in=sorted(unit_slugs or set())).update(enabled=False)
            )

        if schedules is not None:
            kept_ids: List[int] = []
            for sched_spec in schedules:
                unit_obj: ACUnit | None = ACUnit.objects.filter(slug=sched_spec["unit_slug"]).first()
                if unit_obj is None:
                    raise CommandError(
                        f"{schedules_path}: schedule {sched_spec['name']!r}: 'unit_slug' names "
                        f"{sched_spec['unit_slug']!r}, which is not a known unit"
                    )
                schedule, created = ACSchedule.objects.update_or_create(
                    name=sched_spec["name"],
                    unit=unit_obj,
                    defaults=sched_spec["fields"],
                )
                kept_ids.append(schedule.pk)
                result["schedules_created"] += int(created)
            result["schedules"] = len(schedules)
            deleted_count, _ = ACSchedule.objects.exclude(pk__in=kept_ids).delete()
            result["schedules_deleted"] = deleted_count

    return result
