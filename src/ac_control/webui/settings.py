"""Django settings for Mitsubishi AC Control WebUI.

Designed as a public, installable package (`ac-control[webui]`):
- No built-in authentication barriers (intended for trusted home LAN / VPN). Cross-site
  requests are refused by Django's CSRF middleware and a restrictive `ALLOWED_HOSTS` default,
  and `X-Frame-Options: DENY` stops other pages from framing the dashboard.
- Safe defaults outside the CLI: `DEBUG` off, `ALLOWED_HOSTS` limited to `localhost,127.0.0.1`
  and a random per-process `SECRET_KEY` when `DJANGO_SECRET_KEY` is unset.
- Uses SQLite configured for single-worker operation (zero lock contention).
- Loads private home settings (rooms, unit IPs, schedules, `.env`) from `AC_CONTROL_HOME`,
  auto-detecting the active working directory when invoked inside an `ac-control-home` checkout.
"""

from __future__ import annotations

import os
import re
import secrets
import zoneinfo
from pathlib import Path
from typing import Any, Dict

from django.db.backends.signals import connection_created
from django.dispatch import receiver

PACKAGE_DIR: Path = Path(__file__).resolve().parent.parent

PLACEHOLDER_SECRET_KEYS: frozenset[str] = frozenset(
    {
        "change-me",
        "ac-control-public-repo-lan-only-default-key-change-in-home-env",
    }
)


def _parse_dotenv_value(raw: str) -> str:
    """Return the value of a `.env` assignment without its quotes or trailing comment.

    A quoted value keeps everything between its quotes, including `#`. An unquoted value
    drops a trailing comment only where whitespace precedes the `#` (python-dotenv rules),
    so `a#b` is kept as is.

    Args:
        raw: Text after the first `=` of the line.

    Returns:
        Cleaned value.

    """
    value: str = raw.strip()
    if value[:1] in ("'", '"'):
        closing: int = value.find(value[0], 1)
        return value[1:closing] if closing != -1 else value[1:]
    comment: re.Match[str] | None = re.search(r"\s#", value)
    if comment is not None:
        value = value[: comment.start()]
    return value.strip()


def _load_dotenv_file(env_path: Path) -> None:
    """Parse a `.env` file into `os.environ` without external dependencies.

    Variables already present in the real environment win over the file. `export KEY=value`
    lines, a UTF-8 byte order mark and trailing ` # comments` are understood.

    Args:
        env_path: Path to the `.env` file to read if present.

    """
    if not env_path.is_file():
        return
    # utf-8-sig drops a byte order mark that would otherwise become part of the first key.
    for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line: str = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        # Accept shell-style `export KEY=value` so the same file can be sourced by a shell.
        line = re.sub(r"^export\s+", "", line)
        key, _, value = line.partition("=")
        k_clean: str = key.strip()
        if k_clean:
            os.environ.setdefault(k_clean, _parse_dotenv_value(value))


def _expand_path(raw: str, *, base: Path) -> Path:
    """Expand `~` and environment variables before resolving a filesystem path.

    Args:
        raw: Raw path string.
        base: Directory for resolving relative paths.

    Returns:
        Resolved `Path` instance.

    """
    return (base / Path(os.path.expandvars(raw)).expanduser()).resolve()


def _resolve_home_dir() -> Path:
    """Locate the active `ac-control-home` configuration directory.

    Resolution order:
    1. Explicit `AC_CONTROL_HOME` environment variable.
    2. Current working directory if it contains `units.yaml` or `schedules.yaml`.
    3. Bundled/repo `examples/ac-control-home` for local package development & tests.
    4. Current working directory fallback.

    Returns:
        Resolved `Path` to the configuration directory.

    """
    explicit: str = os.environ.get("AC_CONTROL_HOME", "").strip()
    if explicit:
        return _expand_path(explicit, base=Path.cwd())

    cwd: Path = Path.cwd().resolve()
    if (cwd / "units.yaml").is_file() or (cwd / "schedules.yaml").is_file():
        return cwd

    cwd_example: Path = cwd / "examples" / "ac-control-home"
    if (cwd_example / "units.yaml").is_file():
        return cwd_example.resolve()

    for parent in PACKAGE_DIR.parents:
        candidate: Path = parent / "examples" / "ac-control-home"
        if (candidate / "units.yaml").is_file():
            return candidate.resolve()

    return cwd


def _resolve_sqlite_path(home_dir: Path) -> Path | None:
    """Choose the SQLite database path without ever writing inside `site-packages`.

    Args:
        home_dir: Active `AC_CONTROL_HOME` configuration directory.

    Returns:
        Resolved `Path` for the SQLite database file, or `None` when no `SQLITE_DB_PATH` is
        set and `home_dir` has no `units.yaml` (an in-memory database is used instead, so a
        command run from an unrelated directory never leaves a stray `db.sqlite3` there).

    """
    explicit: str = os.environ.get("SQLITE_DB_PATH", "").strip()
    if explicit:
        return _expand_path(explicit, base=home_dir)

    if home_dir.name == "ac-control-home" and home_dir.parent.name == "examples":
        return (home_dir.parent.parent / "db.sqlite3").resolve()

    if (home_dir / "units.yaml").is_file():
        return (home_dir / "db.sqlite3").resolve()
    return None


def _resolve_secret_key() -> str:
    """Return `DJANGO_SECRET_KEY`, or a random per-process key when it is unset or a placeholder.

    Nothing in this app persists signed data (no sessions, auth or messages, and the CSRF
    cookie is not signed), so a random key is always safe and never a value published here.

    Returns:
        Secret key for Django.

    """
    configured: str = os.environ.get("DJANGO_SECRET_KEY", "").strip()
    if configured and configured not in PLACEHOLDER_SECRET_KEYS:
        return configured
    return secrets.token_urlsafe(50)


def _split_env_list(name: str, default: str) -> list[str]:
    """Split a comma-separated environment variable into its non-empty items.

    Args:
        name: Environment variable name.
        default: Value used when the variable is unset or blank.

    Returns:
        List of stripped items.

    """
    raw: str = os.environ.get(name, "").strip() or default
    return [item.strip() for item in raw.split(",") if item.strip()]


def _is_iana_time_zone(name: str) -> bool:
    """Check whether `name` is an IANA time zone key that Django accepts.

    Args:
        name: Candidate time zone name.

    Returns:
        True if `zoneinfo` can load the zone.

    """
    try:
        zoneinfo.ZoneInfo(name)
    except Exception:
        return False
    return True


def _resolve_time_zone() -> str:
    """Pick the time zone for schedules and timestamps.

    Resolution order: `AC_TIME_ZONE`, then `TZ` when it holds an IANA name, then `UTC`.

    Returns:
        IANA time zone name.

    """
    explicit: str = os.environ.get("AC_TIME_ZONE", "").strip()
    if explicit:
        return explicit
    posix_tz: str = os.environ.get("TZ", "").strip()
    # libc also accepts forms such as ':/etc/localtime' that Django rejects at start-up.
    if posix_tz and not posix_tz.startswith(":") and _is_iana_time_zone(posix_tz):
        return posix_tz
    return "UTC"


_cwd_path: Path = Path.cwd().resolve()
if not os.environ.get("AC_CONTROL_HOME", "").strip():
    _load_dotenv_file(_cwd_path / ".env")
AC_CONTROL_HOME: Path = _resolve_home_dir()
_load_dotenv_file(AC_CONTROL_HOME / ".env")

SECRET_KEY: str = _resolve_secret_key()

DEBUG: bool = os.environ.get("DJANGO_DEBUG", "false").strip().lower() in ("1", "true", "yes")

ALLOWED_HOSTS: list[str] = _split_env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")

CSRF_TRUSTED_ORIGINS: list[str] = _split_env_list("DJANGO_CSRF_TRUSTED_ORIGINS", "")
CSRF_FAILURE_VIEW: str = "ac_control.ac_manager.views.csrf_failure"

INSTALLED_APPS: list[str] = [
    "django.contrib.contenttypes",
    "django.contrib.staticfiles",
    "ac_control.ac_manager",
]

MIDDLEWARE: list[str] = [
    "django.middleware.security.SecurityMiddleware",
    # Serves /static/ under Gunicorn with DEBUG off (no collectstatic or nginx needed)
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    # X-Frame-Options: DENY, so another page cannot frame the dashboard and trick clicks on its buttons.
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

LOGGING: Dict[str, Any] = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "plain": {"format": "%(levelname)s %(name)s: %(message)s"},
    },
    "handlers": {
        "stderr": {"class": "logging.StreamHandler", "formatter": "plain"},
    },
    "loggers": {
        "django.request": {"handlers": ["stderr"], "level": "ERROR", "propagate": False},
        "ac_control": {"handlers": ["stderr"], "level": "INFO", "propagate": False},
    },
}

ROOT_URLCONF: str = "ac_control.webui.urls"

TEMPLATES: list[Dict[str, Any]] = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
            ],
        },
    },
]

WSGI_APPLICATION: str = "ac_control.webui.wsgi.application"
ASGI_APPLICATION: str = "ac_control.webui.asgi.application"

SQLITE_DB_PATH: Path | None = _resolve_sqlite_path(AC_CONTROL_HOME)
if SQLITE_DB_PATH is not None:
    # Created here rather than in the CLI so the settings module chosen by --settings governs.
    SQLITE_DB_PATH.parent.mkdir(parents=True, exist_ok=True)

DATABASES: Dict[str, Dict[str, Any]] = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": SQLITE_DB_PATH if SQLITE_DB_PATH is not None else ":memory:",
        "OPTIONS": {
            "timeout": 20,
        },
    }
}


@receiver(connection_created)
def _configure_sqlite_pragma(sender: Any, connection: Any, **kwargs: Any) -> None:
    """Ensure SQLite uses WAL mode and busy_timeout for single-worker reliability.

    Args:
        sender: Database backend class sending the signal.
        connection: Active database connection wrapper.
        **kwargs: Additional signal keyword arguments.

    """
    if connection.vendor == "sqlite":
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
            cursor.execute("PRAGMA busy_timeout=20000;")


LANGUAGE_CODE: str = "en-us"
TIME_ZONE: str = _resolve_time_zone()
USE_I18N: bool = True
USE_TZ: bool = True

STATIC_URL: str = "/static/"
WHITENOISE_USE_FINDERS: bool = True
DEFAULT_AUTO_FIELD: str = "django.db.models.BigAutoField"

DISPLAY_TEMP_UNIT: str = os.environ.get("DISPLAY_TEMP_UNIT", "C").upper()
