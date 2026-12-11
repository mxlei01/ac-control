"""ASGI config for Mitsubishi AC Control WebUI."""

from __future__ import annotations

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "ac_control.webui.settings")

application = get_asgi_application()
