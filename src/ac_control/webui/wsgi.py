"""WSGI config for Mitsubishi AC Control WebUI (run with 1 worker to avoid SQLite contention)."""

from __future__ import annotations

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "ac_control.webui.settings")

application = get_wsgi_application()
