"""WSGI config for Mitsubishi AC Control WebUI (run with 1 worker to avoid SQLite contention).

Requests are handled one at a time (`OneRequestAtATime`); the server's threads are there to wait for clients.
"""

from __future__ import annotations

import io
import os
import threading
from typing import Iterable
from wsgiref.types import StartResponse, WSGIApplication, WSGIEnvironment

from django.conf import settings
from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "ac_control.webui.settings")


class OneRequestAtATime:
    """WSGI application that passes requests on to another one at a time, however many threads the server has.

    SQLite keeps a single writer, and no request sees another one half done. A client that sends nothing, or stops
    in the middle of its request, holds one of the server's threads but nobody's turn: that is why the body is read
    before the turn is taken.
    """

    def __init__(self, application: WSGIApplication) -> None:
        """Wrap a WSGI application.

        Args:
            application: The application that handles the requests.

        """
        self._application: WSGIApplication = application
        self._turn: threading.Lock = threading.Lock()

    def __call__(self, environ: WSGIEnvironment, start_response: StartResponse) -> Iterable[bytes]:
        """Read the request's body, wait for the turn and handle the request.

        Args:
            environ: WSGI environment of the request.
            start_response: WSGI callback that takes the status and headers.

        Returns:
            The response body; the server sends it after the turn has passed on.

        """
        try:
            length: int = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            length = 0
        # The application never gets the client's own stream: reading from it during the turn would wait for the client.
        # A longer body counts as empty. No page sends one, and Django refuses it by its announced length.
        accepted: bool = 0 < length <= settings.DATA_UPLOAD_MAX_MEMORY_SIZE
        environ["wsgi.input"] = io.BytesIO(environ["wsgi.input"].read(length) if accepted else b"")
        with self._turn:
            return self._application(environ, start_response)


application: OneRequestAtATime = OneRequestAtATime(get_wsgi_application())
