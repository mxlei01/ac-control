"""Tests for the WSGI entry point: one request at a time, and clients that stall do not take a turn."""

from __future__ import annotations

import io
import threading
from typing import Any, Callable, Iterable

from ac_control.webui.wsgi import OneRequestAtATime, application


def ignore_start(status: str, headers: list[tuple[str, str]], exc_info: Any = None) -> Callable[[bytes], object]:
    """Stand in for the server's `start_response`.

    Args:
        status: Status line.
        headers: Response headers.
        exc_info: Exception information, if any.

    Returns:
        A `write` callable that is not used.

    """
    return lambda data: None


class NeverSent(io.RawIOBase):
    """A request body that does not arrive until the test ends."""

    def __init__(self) -> None:
        """Prepare the two events: the body was asked for, and the test is over."""
        super().__init__()
        self.asked: threading.Event = threading.Event()
        self.over: threading.Event = threading.Event()

    def read(self, size: int = -1, /) -> bytes:
        """Block like a socket whose client has stopped sending.

        Args:
            size: Number of bytes asked for.

        Returns:
            Nothing, once the test is over.

        """
        self.asked.set()
        self.over.wait(30.0)
        return b""


def test_requests_on_several_threads_are_handled_one_at_a_time() -> None:
    """A second request enters the application only after the first one has left it."""
    order: list[str] = []
    first_is_in: threading.Event = threading.Event()
    first_may_leave: threading.Event = threading.Event()

    def app(environ: dict[str, Any], start_response: Any) -> Iterable[bytes]:
        order.append(f"in {environ['PATH_INFO']}")
        if environ["PATH_INFO"] == "/first":
            first_is_in.set()
            first_may_leave.wait(30.0)
        order.append(f"out {environ['PATH_INFO']}")
        return [b"ok"]

    served: OneRequestAtATime = OneRequestAtATime(app)
    first: threading.Thread = threading.Thread(target=served, args=({"PATH_INFO": "/first"}, ignore_start))
    second: threading.Thread = threading.Thread(target=served, args=({"PATH_INFO": "/second"}, ignore_start))
    first.start()
    assert first_is_in.wait(10.0)
    second.start()
    second.join(0.3)
    waiting: bool = second.is_alive()
    first_may_leave.set()
    first.join(10.0)
    second.join(10.0)
    assert waiting
    assert order == ["in /first", "out /first", "in /second", "out /second"]


def test_a_body_that_never_arrives_does_not_take_the_turn() -> None:
    """While one client owes its body, another client's request is handled."""
    body: NeverSent = NeverSent()
    handled: list[str] = []

    def app(environ: dict[str, Any], start_response: Any) -> Iterable[bytes]:
        handled.append(f"{environ['PATH_INFO']} {environ['wsgi.input'].read()!r}")
        return [b"ok"]

    served: OneRequestAtATime = OneRequestAtATime(app)
    owing: dict[str, Any] = {"PATH_INFO": "/owing", "CONTENT_LENGTH": "15", "wsgi.input": body}
    other: dict[str, Any] = {"PATH_INFO": "/other", "CONTENT_LENGTH": "15"}
    other["wsgi.input"] = io.BytesIO(b'{"power": "ON"}and the next request')
    stalled: threading.Thread = threading.Thread(target=served, args=(owing, ignore_start), daemon=True)
    stalled.start()
    assert body.asked.wait(10.0)
    quick: threading.Thread = threading.Thread(target=served, args=(other, ignore_start), daemon=True)
    quick.start()
    quick.join(10.0)
    handled_meanwhile: list[str] = [*handled]
    body.over.set()
    stalled.join(10.0)
    assert handled_meanwhile == ['/other b\'{"power": "ON"}\'']


def test_a_failing_request_passes_the_turn_on() -> None:
    """An exception in the application does not block the requests after it."""

    def app(environ: dict[str, Any], start_response: Any) -> Iterable[bytes]:
        if environ["PATH_INFO"] == "/bad":
            raise RuntimeError("planted")
        return [b"ok"]

    served: OneRequestAtATime = OneRequestAtATime(app)
    try:
        served({"PATH_INFO": "/bad"}, ignore_start)
    except RuntimeError as exc:
        assert str(exc) == "planted"
    answers: list[Iterable[bytes]] = []
    after: threading.Thread = threading.Thread(
        target=lambda: answers.append(served({"PATH_INFO": "/good"}, ignore_start)), daemon=True
    )
    after.start()
    after.join(10.0)
    assert answers == [[b"ok"]]


def test_a_body_too_long_to_accept_is_not_read() -> None:
    """A body over Django's 2.5 MB limit, or one without a usable length, counts as empty."""
    seen: list[bytes] = []

    def app(environ: dict[str, Any], start_response: Any) -> Iterable[bytes]:
        seen.append(environ["wsgi.input"].read())
        return [b"ok"]

    given: list[io.BytesIO] = [io.BytesIO(b"body") for _ in range(4)]
    for length, body in zip(("2621441", "many", "", "-1"), given):
        OneRequestAtATime(app)({"CONTENT_LENGTH": length, "wsgi.input": body}, ignore_start)
    assert seen == [b"", b"", b"", b""]
    assert [body.tell() for body in given] == [0, 0, 0, 0]


def test_a_long_form_is_refused_without_waiting_for_it() -> None:
    """Django looks for its CSRF token in a form's body, whatever the length: that must not wait for the client."""
    body: NeverSent = NeverSent()
    answers: list[str] = []
    environ: dict[str, Any] = {
        "REQUEST_METHOD": "POST",
        "PATH_INFO": "/api/units/den/update",
        "SERVER_NAME": "localhost",
        "SERVER_PORT": "8000",
        "CONTENT_TYPE": "multipart/form-data; boundary=x",
        "CONTENT_LENGTH": "3000000",
        # Without the cookie Django refuses the request before it looks at the form.
        "HTTP_COOKIE": f"csrftoken={'a' * 32}",
        "wsgi.input": body,
    }
    asking: threading.Thread = threading.Thread(
        target=application, args=(environ, lambda status, headers, exc_info=None: answers.append(status)), daemon=True
    )
    asking.start()
    asking.join(10.0)
    answered_meanwhile: list[str] = [*answers]
    body.over.set()
    asking.join(10.0)
    assert answered_meanwhile == ["403 Forbidden"]
    assert not body.asked.is_set()


def test_the_served_application_is_the_guarded_one() -> None:
    """Gunicorn and the development server load `application`, which hands out turns."""
    assert isinstance(application, OneRequestAtATime)
