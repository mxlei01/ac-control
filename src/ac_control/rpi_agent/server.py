#!/usr/bin/env python3
"""Raspberry Pi Zero 2 W HTTP REST agent for Mitsubishi CN105 control.

Runs as a lightweight daemon on each Raspberry Pi Zero 2 W wired to a Mitsubishi Electric
indoor unit's CN105 port, with a status LED (MV5754A) and Over-The-Air (OTA) code update
support. The design has no physical switch.

Endpoints: `GET /api/health` and `GET /api/state` (`?refresh=1` polls the unit first); `POST /api/state`
(settings), `POST /api/toggle` (power, starting from the unit's own state), `POST /api/ota/update`,
`POST /api/system/action` (`restart_agent`) and `POST /api/led/test`, which blinks the LED three times
and restores it, so a builder can check that the agent really drives the LED; a second LED test sent
while one is running is answered at once without blinking. `POST /api/toggle` and
`POST /api/led/test` need no body. A GET on a POST-only path gets 404, like any unknown path.

The HTTP API is meant for the WebUI on the home LAN, not for web pages. Requests are served on
threads with a per-connection timeout; any POST that carries an `Origin` header is refused;
the `Host` header must name the node locally (or be listed in `RPI_AGENT_ALLOWED_HOSTS`);
POST bodies must be JSON and at most 1 MiB. Every error, including an unsupported method or a
malformed request line, is answered with a JSON body.

A command the indoor unit could not take gets 503: the UART is unavailable, the unit does not
answer the handshake, it has never shown its settings and does not answer the settings request
the agent sends before its first command, or it does not answer the command. One it answered with
`0x61` response code `0xFF` is read back like any other: 200 when the read-back shows every
requested value, otherwise 502 with the response code and what the read-back showed (or that it
was not answered). One it acknowledged but whose settings read-back did not confirm it (no answer
to either of two reads, other settings after the second, or a wide vane the unit does not report)
gets 202 with `applied` true, `confirmed` false, the `requested` settings, the `unconfirmed` fields
and the `unreported` ones (fields the unit's settings reply does not carry, which no refresh can
confirm), because it was most likely applied.

`state.unanswered` lists the readings (`room_temp`, `operating`) whose value is not the unit's answer
to the agent's most recent request for it: both from start-up until a refresh gets their answers, and
any whose request then gets no valid reply (the link stays up for them and they keep their last
values); it is empty in mock mode, where the simulator supplies both. `state.target_temp_step` is the
setpoint step in degrees C that the unit's last settings reply shows it can hold, 0.5 or 1.0. The serial
speed is 2400 baud unless the agent is started with `--baud 9600` (or `RPI_AGENT_BAUD=9600`);
`GET /api/health` reports it as `baudrate`.

The CN105 module paces the conversation like the reference implementations (frames at least 1 s
apart, 2 s after opening the port). Nothing polls in the background, so a refresh usually finds the
link stale (no frame for 10 s) and adds a handshake: with prompt replies a refresh takes about 3 s
(about 2 s if the unit answered in the last 10 s) and a command 1 to 4.5 s; a freshly opened port
adds 2 s, and the settings request before the first command 1 s. Replies that need no CN105
traffic (health, cached state, the LED test) do not wait for that. A restart (`restart_agent`, or
an OTA push with `restart`) waits for a CN105 transaction in progress before the process exits.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import logging
import os
import re
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar, Dict, Optional, Tuple, Type
from urllib.parse import parse_qs, urlparse

from .cn105 import (
    DEFAULT_BAUD_RATE,
    SUPPORTED_BAUD_RATES,
    ACState,
    CN105CommandRejectedError,
    CN105LinkError,
    CN105UnconfirmedError,
    MitsubishiCN105,
)
from .gpio_controller import LED_TEST_BLINKS, GPIOController, LedTestResult
from .ota import (
    AGENT_DIR,
    MOCK_RESTART_SKIPPED_REASON,
    OTARestoreError,
    apply_ota_bundle,
    compute_agent_version,
    get_system_info,
    schedule_self_restart,
)

logger: logging.Logger = logging.getLogger("rpi_agent")

MAX_BODY_BYTES: int = 1024 * 1024
REQUEST_TIMEOUT_SECONDS: float = 15.0
ALLOWED_HOSTS_ENV: str = "RPI_AGENT_ALLOWED_HOSTS"
LOCAL_HOST_SUFFIXES: Tuple[str, ...] = (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain")
SETTINGS_FIELDS: Tuple[str, ...] = ("power", "mode", "target_temp", "fan_speed", "vane", "wide_vane")
LED_TEST_MOCK_SKIPPED_REASON: str = "mock mode was requested (--mock or RPI_AGENT_MOCK), so no real LED was driven"
LED_TEST_FALLBACK_SKIPPED_REASON: str = (
    "gpiozero hardware unavailable (see the journal), so virtual GPIO is in use and no real LED was driven"
)
LED_TEST_BUSY_SKIPPED_REASON: str = "an LED test is already running"
# After an early error response, at most this much of an unread body is read and dropped, for at most
# _DISCARD_SECONDS, so that closing the socket does not reset the connection before the client reads the reply.
_DISCARD_LIMIT_BYTES: int = 4 * MAX_BODY_BYTES
_DISCARD_SECONDS: float = 2.0
_SINGLE_LABEL_RE: re.Pattern[str] = re.compile(r"^[a-z0-9_-]+$")


def _host_name_from_header(host_header: str) -> str:
    """Extract the lower-case host name from a `Host` header value, dropping any port.

    Args:
        host_header: Raw `Host` header value, e.g. `192.168.1.20:8081`, `[::1]:8081` or `pi.lan`.

    Returns:
        Host name or IP literal without port, brackets or trailing dot.

    """
    value: str = host_header.strip()
    if value.startswith("["):
        end: int = value.find("]")
        return value[1:end].lower() if end != -1 else value.lower()
    # A single colon separates a port; several colons mean an unbracketed IPv6 literal.
    if value.count(":") == 1:
        value = value.split(":", 1)[0]
    return value.rstrip(".").lower()


def is_allowed_host(host_header: Optional[str], extra_hosts: str = "") -> bool:
    """Check a `Host` header against the names a LAN client can use, to block DNS rebinding.

    Allowed: no header, an IP literal, `localhost`, a single-label name, a name ending in `.local`,
    `.lan`, `.home`, `.home.arpa`, `.internal` or `.localdomain`, or a name in `extra_hosts`.

    Args:
        host_header: The request's `Host` header, or None if it has none.
        extra_hosts: Comma-separated extra names (the `RPI_AGENT_ALLOWED_HOSTS` value).

    Returns:
        True if the request may be served.

    """
    if host_header is None or not host_header.strip():
        return True
    name: str = _host_name_from_header(host_header)
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    if name == "localhost" or _SINGLE_LABEL_RE.match(name) or name.endswith(LOCAL_HOST_SUFFIXES):
        return True
    allowed: set[str] = {entry.strip().rstrip(".").lower() for entry in extra_hosts.split(",") if entry.strip()}
    return name in allowed


def parse_baud_rate(text: str) -> int:
    """Read a CN105 serial speed given on the command line (`--baud`) or in `RPI_AGENT_BAUD`.

    Args:
        text: The value as given, such as `2400` or `9600`.

    Returns:
        The speed in baud.

    Raises:
        argparse.ArgumentTypeError: If the value is not one of `SUPPORTED_BAUD_RATES`.

    """
    value: str = text.strip()
    if value.isascii() and value.isdigit() and int(value) in SUPPORTED_BAUD_RATES:
        return int(value)
    raise argparse.ArgumentTypeError(
        f"the CN105 serial speed must be {' or '.join(str(rate) for rate in SUPPORTED_BAUD_RATES)} baud, not "
        f"{text!r}; set it with --baud or the RPI_AGENT_BAUD environment variable (2400 unless the indoor unit "
        "answers only at 9600)"
    )


class AgentRuntime:
    """Holds the CN105 controller, GPIO controller, and OTA state for a single Raspberry Pi Zero 2 W node."""

    def __init__(
        self,
        node_name: str = "rpi-zero-ac",
        serial_port: str = "/dev/serial0",
        led_pin: int = 17,
        mock: bool = False,
        ota_target_dir: Optional[Path] = None,
        baudrate: int = DEFAULT_BAUD_RATE,
    ) -> None:
        """Create the GPIO and CN105 controllers and run the first CN105 handshake.

        Args:
            node_name: Logical identifier for this node.
            serial_port: UART device path wired to CN105.
            led_pin: BCM GPIO pin of the status LED.
            mock: Whether simulated CN105 and GPIO were explicitly requested (`--mock` or `RPI_AGENT_MOCK`).
            ota_target_dir: Directory that OTA updates write to (defaults to this package's directory).
            baudrate: CN105 serial speed, 2400 or 9600 (`SUPPORTED_BAUD_RATES`).

        """
        self.node_name: str = node_name
        self.started_at: float = time.time()
        self.ota_target_dir: Path = ota_target_dir or AGENT_DIR
        # Restarts are gated on what was requested, never on a runtime fallback.
        self.requested_mock: bool = mock
        # Hash of the module files this process loaded; OTA changes the files on disk, not this.
        self.running_version: str = compute_agent_version(AGENT_DIR)

        self.gpio: GPIOController = GPIOController(led_pin=led_pin, mock=mock)
        self.cn105: MitsubishiCN105 = MitsubishiCN105(
            serial_port=serial_port,
            baudrate=baudrate,
            mock=mock,
            on_state_change=self._on_ac_state_change,
            on_serial_activity=self.gpio.pulse_activity,
        )
        self.cn105.connect()

    def _on_ac_state_change(self, state: ACState) -> None:
        """Light the LED when the state just read from the unit has power ON, and turn it off otherwise.

        Args:
            state: The AC state after the change.

        """
        self.gpio.set_led(state.power == "ON")

    def version_info(self) -> Dict[str, str]:
        """Return the on-disk and running agent versions.

        Returns:
            Dictionary with `agent_version` and `installed_version` (files in the OTA target directory)
            and `running_version` (code loaded by this process).

        """
        installed: str = compute_agent_version(self.ota_target_dir)
        return {
            "agent_version": installed,
            "installed_version": installed,
            "running_version": self.running_version,
        }

    def get_payload(self, refresh: bool = False) -> Dict[str, Any]:
        """Build the full JSON status payload for this node.

        Args:
            refresh: Whether to poll the CN105 serial bus before returning.

        Returns:
            Dictionary containing node metadata, AC state, GPIO telemetry, and OTA version.

        """
        state: ACState = self.cn105.poll_status() if refresh else self.cn105.state
        versions: Dict[str, str] = self.version_info()
        sys_info: Dict[str, Any] = get_system_info()
        sys_info["agent_version"] = versions["agent_version"]
        return {
            "node": self.node_name,
            "uptime_seconds": round(time.time() - self.started_at, 1),
            **versions,
            "system": sys_info,
            "state": state.to_dict(),
            "gpio": self.gpio.to_dict(),
        }

    def run_led_test(self) -> Dict[str, Any]:
        """Blink the status LED (`POST /api/led/test`) and say whether a real LED pin was driven.

        With a real pin the reply comes after the pattern (about 2 s), once the LED shows its stored
        state again. With virtual GPIO, or while another LED test is running, it comes at once, with
        `driven` false and the reason.

        Returns:
            Reply with `ok`, `led_pin`, `blinks`, `driven`, `led_state`, `gpio_mock_mode` and
            `led_test_skipped_reason` (empty when the LED was driven).

        """
        result: LedTestResult = self.gpio.blink_test()
        driven: bool = result is LedTestResult.BLINKED
        skipped_reason: str = ""
        if result is LedTestResult.ALREADY_RUNNING:
            skipped_reason = LED_TEST_BUSY_SKIPPED_REASON
        elif result is LedTestResult.VIRTUAL_GPIO:
            # Requested mock is said apart from the gpiozero fallback, which is a provisioning fault.
            skipped_reason = LED_TEST_MOCK_SKIPPED_REASON if self.requested_mock else LED_TEST_FALLBACK_SKIPPED_REASON
        return {
            "ok": True,
            "led_pin": self.gpio.led_pin,
            "blinks": LED_TEST_BLINKS if driven else 0,
            "driven": driven,
            "led_state": self.gpio.led_state,
            "gpio_mock_mode": self.gpio.mock,
            "led_test_skipped_reason": skipped_reason,
        }

    def request_restart(self) -> Tuple[bool, str]:
        """Restart the agent unless mock mode was explicitly requested.

        The restart waits for a CN105 transaction in progress (`MitsubishiCN105.hold_idle`) before the
        process exits.

        Returns:
            Tuple of whether a restart was scheduled and the reason it was skipped (empty if scheduled).

        """
        if self.requested_mock:
            return False, MOCK_RESTART_SKIPPED_REASON
        schedule_self_restart(hold_cn105=self.cn105.hold_idle)
        return True, ""


def make_handler(runtime: AgentRuntime) -> Type[BaseHTTPRequestHandler]:
    """Create a request handler class bound to the given `AgentRuntime`.

    Args:
        runtime: Active `AgentRuntime` instance for this node.

    Returns:
        Subclass of `BaseHTTPRequestHandler` serving the agent REST and OTA endpoints.

    """

    class AgentHTTPRequestHandler(BaseHTTPRequestHandler):
        """HTTP request handler for the Raspberry Pi Zero 2 W CN105 agent."""

        # Applies to every socket read and write, so a stalled or half-open client cannot hold a thread forever.
        timeout: ClassVar[Optional[float]] = REQUEST_TIMEOUT_SECONDS
        _response_started: bool = False

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            """Log an HTTP request to the module logger.

            Args:
                format: Format string for the log message.
                *args: Format arguments.

            """
            logger.info("%s - %s", self.address_string(), format % args)

        def _send_json(self, status: int, data: Dict[str, Any]) -> None:
            """Send a JSON response.

            Args:
                status: HTTP status code.
                data: JSON-serialisable response body.

            """
            body: bytes = json.dumps(data).encode("utf-8")
            self._response_started = True
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def send_error(self, code: int, message: Optional[str] = None, explain: Optional[str] = None) -> None:
            """Answer errors raised by the base class (unknown method, bad request line, huge headers) with JSON.

            Args:
                code: HTTP status code.
                message: Error description; the standard reason phrase for `code` when None.
                explain: Longer explanation from the base class (not sent).

            """
            reason: str = message or self.responses.get(code, ("Error", ""))[0]
            self.log_error("code %d, message %s", code, reason)
            self._response_started = True
            # The status line carries only the standard phrase; the detail goes into the JSON body.
            self.send_response(code)
            self.send_header("Connection", "close")
            body: bytes = b""
            if code >= 200 and code not in (HTTPStatus.NO_CONTENT, HTTPStatus.RESET_CONTENT, HTTPStatus.NOT_MODIFIED):
                body = json.dumps({"ok": False, "error": reason}).encode("utf-8")
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD" and body:
                self.wfile.write(body)
            self.close_connection = True

        def _declared_body_length(self) -> int:
            """Return the `Content-Length` of the request when it is a valid non-negative integer, else 0.

            Returns:
                Declared body length in bytes.

            """
            raw: str = (self.headers.get("Content-Length") or "").strip()
            return int(raw) if raw.isascii() and raw.isdigit() else 0

        def _reject(self, status: int, message: str) -> None:
            """Answer with a JSON error without reading the body, then drop the unread body and close.

            Args:
                status: HTTP status code.
                message: Error message for the JSON body.

            """
            self._send_json(status, {"ok": False, "error": message})
            self.close_connection = True
            self.wfile.flush()
            remaining: int = min(self._declared_body_length(), _DISCARD_LIMIT_BYTES)
            deadline: float = time.monotonic() + _DISCARD_SECONDS
            try:
                self.connection.settimeout(0.5)
                while remaining > 0 and time.monotonic() < deadline:
                    # rfile has usually buffered the body bytes that came with the headers; read1 returns
                    # those first and makes at most one socket read, so a short body is dropped at once.
                    chunk: bytes = self.rfile.read1(min(remaining, 65536))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except OSError:
                # The client stopped sending or went away; the response has already been written.
                pass

        def _send_internal_error(self, exc: Exception) -> None:
            """Log an unexpected exception and answer with a JSON 500 if no response was started.

            Args:
                exc: The exception raised while handling the request.

            """
            logger.exception("Unhandled error while serving %s %s", self.command, self.path)
            if self._response_started:
                self.close_connection = True
                return
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"Internal agent error: {exc}"})

        def _check_host(self) -> bool:
            """Refuse requests whose `Host` header names a host outside the LAN (DNS rebinding).

            Returns:
                True if the request may proceed; otherwise a 403 has been sent.

            """
            host_header: Optional[str] = self.headers.get("Host")
            if is_allowed_host(host_header, os.environ.get(ALLOWED_HOSTS_ENV, "")):
                return True
            self._reject(
                HTTPStatus.FORBIDDEN,
                f"Host {host_header!r} is not allowed. Use the node's IP address, localhost, a single-label "
                f"name or a name ending in {', '.join(LOCAL_HOST_SUFFIXES)}, or add it to the comma-separated "
                f"{ALLOWED_HOSTS_ENV} environment variable on the Pi.",
            )
            return False

        def _read_body(self) -> Optional[bytes]:
            """Check the body framing, size and media type, then read the body.

            Returns:
                The body (`b""` when there is none), or None when an error response has been sent.

            """
            if self.headers.get("Transfer-Encoding") is not None:
                self._reject(
                    HTTPStatus.LENGTH_REQUIRED, "Chunked request bodies are not supported; send Content-Length"
                )
                return None
            raw_length: str = (self.headers.get("Content-Length") or "0").strip()
            if not (raw_length.isascii() and raw_length.isdigit()):
                self._reject(HTTPStatus.BAD_REQUEST, "Invalid Content-Length header")
                return None
            length: int = int(raw_length)
            if length == 0:
                return b""
            if length > MAX_BODY_BYTES:
                self._reject(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    f"Request body of {length} bytes exceeds the {MAX_BODY_BYTES}-byte limit",
                )
                return None
            # A JSON media type forces a CORS preflight in browsers, which this agent never answers.
            media_type: str = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if media_type != "application/json":
                self._reject(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "POST bodies must have Content-Type application/json")
                return None
            try:
                body: bytes = self.rfile.read(length)
            except TimeoutError:
                # The base class would swallow this and close the connection without any reply.
                self._send_json(
                    HTTPStatus.REQUEST_TIMEOUT,
                    {"ok": False, "error": f"Request body not received within {self.timeout:g} s"},
                )
                self.close_connection = True
                return None
            if len(body) < length:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Request body ended early"})
                self.close_connection = True
                return None
            return body

        @staticmethod
        def _parse_json_object(body: bytes) -> Tuple[Dict[str, Any], str]:
            """Decode a request body as a JSON object.

            Args:
                body: Raw request body; empty means `{}`.

            Returns:
                Tuple of the decoded object and an error message (empty on success).

            """
            if not body:
                return {}, ""
            try:
                parsed: Any = json.loads(body.decode("utf-8"))
            except Exception as exc:
                return {}, f"Invalid JSON body: {exc}"
            if not isinstance(parsed, dict):
                return {}, "JSON body must be an object"
            return parsed, ""

        def do_GET(self) -> None:
            """Handle GET requests for `/api/health` and `/api/state`."""
            self._response_started = False
            if not self._check_host():
                return
            try:
                self._handle_get()
            except Exception as exc:
                self._send_internal_error(exc)

        def _handle_get(self) -> None:
            """Serve a GET request after the host check."""
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)

            if parsed.path == "/api/health":
                versions: Dict[str, str] = runtime.version_info()
                sys_info: Dict[str, Any] = get_system_info()
                sys_info["agent_version"] = versions["agent_version"]
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "node": runtime.node_name,
                        "uptime_seconds": round(time.time() - runtime.started_at, 1),
                        **versions,
                        "serial_port": runtime.cn105.serial_port,
                        "baudrate": runtime.cn105.baudrate,
                        "mock_mode": runtime.requested_mock,
                        "connected": runtime.cn105.state.connected,
                        "link_error": runtime.cn105.state.link_error,
                        "gpio": runtime.gpio.to_dict(),
                        "system": sys_info,
                    },
                )
                return

            if parsed.path == "/api/state":
                refresh: bool = qs.get("refresh", ["0"])[0] in ("1", "true", "yes")
                self._send_json(HTTPStatus.OK, runtime.get_payload(refresh=refresh))
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:
            """Check the Host, Origin and body of a POST, then serve it (the paths are in the module docstring)."""
            self._response_started = False
            if not self._check_host():
                return
            # Browsers add Origin to every cross-site POST (forms and no-cors fetches included); the WebUI never does.
            if self.headers.get("Origin") is not None:
                self._reject(HTTPStatus.FORBIDDEN, "Requests carrying an Origin header are refused")
                return
            body: Optional[bytes] = self._read_body()
            if body is None:
                return
            try:
                payload, err = self._parse_json_object(body)
                if err:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": err})
                    return
                self._handle_post(urlparse(self.path).path, payload)
            except Exception as exc:
                self._send_internal_error(exc)

        def _send_command_failure(self, exc: Exception) -> None:
            """Answer a CN105 command that did not complete normally.

            Acknowledged but not confirmed by the read-back: 202 with the full payload, `applied` true,
            `confirmed` false, the `requested` settings, the `unconfirmed` fields and the `unreported` ones
            (which the unit's settings reply does not carry), since the unit most likely applied it. Answered
            with response code `0xFF` and not shown by the read-back: JSON 502. Not sent or not acknowledged:
            JSON 503. Every reply carries the cached state.

            Args:
                exc: A `CN105UnconfirmedError`, `CN105CommandRejectedError` or `CN105LinkError`.

            """
            if isinstance(exc, CN105UnconfirmedError):
                payload: Dict[str, Any] = runtime.get_payload(refresh=False)
                payload.update(
                    {
                        "applied": True,
                        "confirmed": False,
                        "requested": exc.requested,
                        "unconfirmed": list(exc.unconfirmed),
                        "unreported": list(exc.unreported),
                        "error": str(exc),
                    }
                )
                self._send_json(HTTPStatus.ACCEPTED, payload)
                return
            status: HTTPStatus = (
                HTTPStatus.BAD_GATEWAY if isinstance(exc, CN105CommandRejectedError) else HTTPStatus.SERVICE_UNAVAILABLE
            )
            self._send_json(status, {"error": str(exc), "state": runtime.cn105.state.to_dict()})

        def _handle_post(self, path: str, payload: Dict[str, Any]) -> None:
            """Serve a POST request whose body has been checked and decoded.

            Args:
                path: Request path.
                payload: Decoded JSON object (empty when the request had no body).

            """
            if path == "/api/toggle":
                try:
                    runtime.cn105.toggle_power()
                except (CN105LinkError, CN105CommandRejectedError) as exc:
                    self._send_command_failure(exc)
                    return
                self._send_json(HTTPStatus.OK, runtime.get_payload(refresh=False))
                return

            if path == "/api/led/test":
                # No body is needed and a JSON object is ignored, as for /api/toggle; the reply waits for the
                # blinks, unless another LED test is running, when it comes at once.
                self._send_json(HTTPStatus.OK, runtime.run_led_test())
                return

            if path == "/api/state":
                # JSON null means "leave unchanged", as in the WebUI.
                changes: Dict[str, Any] = {
                    name: payload[name] for name in SETTINGS_FIELDS if payload.get(name) is not None
                }
                if not changes:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": f"No known setting in the request; expected one of {', '.join(SETTINGS_FIELDS)}"},
                    )
                    return
                try:
                    runtime.cn105.apply_settings(
                        power=changes.get("power"),
                        mode=changes.get("mode"),
                        target_temp=changes.get("target_temp"),
                        fan_speed=changes.get("fan_speed"),
                        vane=changes.get("vane"),
                        wide_vane=changes.get("wide_vane"),
                    )
                except (CN105LinkError, CN105CommandRejectedError) as exc:
                    self._send_command_failure(exc)
                    return
                except (ValueError, TypeError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                self._send_json(HTTPStatus.OK, runtime.get_payload(refresh=False))
                return

            if path == "/api/ota/update":
                restart: Any = payload.get("restart", True)
                if not isinstance(restart, bool):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'restart' must be true or false"})
                    return
                try:
                    runtime.gpio.pulse_activity()
                    result: Dict[str, Any] = apply_ota_bundle(
                        files=payload.get("files", {}),
                        target_dir=runtime.ota_target_dir,
                        restart=restart,
                        mock=runtime.requested_mock,
                        hold_cn105=runtime.cn105.hold_idle,
                    )
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return
                except OTARestoreError as exc:
                    # The message says which modules could not be put back and where the backup is.
                    logger.exception("OTA install failed and the previous agent files could not all be restored")
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                    return
                except Exception as exc:
                    logger.exception("OTA install failed")
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {"ok": False, "error": f"OTA install failed; the previous agent files were kept: {exc}"},
                    )
                    return
                result["running_version"] = runtime.running_version
                self._send_json(HTTPStatus.OK, result)
                return

            if path == "/api/system/action":
                action: str = str(payload.get("action", "")).strip()
                if action == "restart_agent":
                    restarting, skipped_reason = runtime.request_restart()
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "action": "restart_agent",
                            "mock_mode": runtime.requested_mock,
                            "restarting": restarting,
                            "restart_skipped_reason": skipped_reason,
                        },
                    )
                    return
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Unsupported system action: {action}"})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    return AgentHTTPRequestHandler


def create_server(
    host: str = "0.0.0.0",  # nosec
    port: int = 8081,
    node_name: str = "rpi-zero-ac",
    serial_port: str = "/dev/serial0",
    led_pin: int = 17,
    mock: bool = False,
    ota_target_dir: Optional[Path] = None,
    baudrate: int = DEFAULT_BAUD_RATE,
) -> Tuple[ThreadingHTTPServer, AgentRuntime]:
    """Instantiate the threaded HTTP server and the `AgentRuntime`.

    CN105 access is serialised by the controller's lock and OTA installs by their own lock, so
    requests can be served on separate threads; one stalled client no longer blocks the others.

    Args:
        host: Bind address for the HTTP server.
        port: Bind TCP port.
        node_name: Logical identifier for this Raspberry Pi Zero 2 W node.
        serial_port: Device path for the CN105 UART.
        led_pin: BCM GPIO pin connected to the MV5754A red LED.
        mock: Whether to use simulated CN105 and GPIO backends.
        ota_target_dir: Optional custom directory for OTA updates (used in tests).
        baudrate: CN105 serial speed, 2400 or 9600 (`SUPPORTED_BAUD_RATES`).

    Returns:
        Tuple of `(ThreadingHTTPServer, AgentRuntime)`.

    """
    runtime: AgentRuntime = AgentRuntime(
        node_name=node_name,
        serial_port=serial_port,
        led_pin=led_pin,
        mock=mock,
        ota_target_dir=ota_target_dir,
        baudrate=baudrate,
    )
    server: ThreadingHTTPServer = ThreadingHTTPServer((host, port), make_handler(runtime))
    # Handler threads must not keep the process alive during a restart or shutdown.
    server.daemon_threads = True
    return server, runtime


def main() -> None:
    """CLI entry point for the Raspberry Pi Zero 2 W CN105 HTTP agent."""
    parser = argparse.ArgumentParser(description="Mitsubishi CN105 Raspberry Pi Zero 2 W Agent")
    parser.add_argument(
        "--print-dir",
        action="store_true",
        help="Print the filesystem path containing the standalone rpi_agent modules and exit.",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("RPI_AGENT_HOST", "0.0.0.0"),  # nosec
        help="Bind address (default: 0.0.0.0)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("RPI_AGENT_PORT", "8081")),
        help="Bind port (default: 8081)",
    )
    parser.add_argument(
        "--node-name",
        default=os.environ.get("RPI_AGENT_NAME", "rpi-zero-ac"),
        help="Logical node name",
    )
    parser.add_argument(
        "--serial-port",
        default=os.environ.get("RPI_AGENT_SERIAL", "/dev/serial0"),
        help="UART device path connected to CN105 (default: /dev/serial0)",
    )
    parser.add_argument(
        "--baud",
        type=parse_baud_rate,
        # A string default goes through parse_baud_rate too, so a bad RPI_AGENT_BAUD is refused like a bad --baud.
        default=os.environ.get("RPI_AGENT_BAUD", str(DEFAULT_BAUD_RATE)),
        help=(
            "CN105 serial speed, 2400 or 9600 baud, always 8E1 (default: 2400, or RPI_AGENT_BAUD). Use 9600 only "
            "for an indoor unit that does not answer at 2400; the agent never changes the speed by itself."
        ),
    )
    parser.add_argument(
        "--led-pin",
        type=int,
        default=int(os.environ.get("RPI_AGENT_LED_PIN", "17")),
        help="BCM GPIO pin for MV5754A red LED (default: 17)",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        default=os.environ.get("RPI_AGENT_MOCK", "0") in ("1", "true", "yes"),
        help="Run with simulated CN105 serial & GPIO",
    )
    args = parser.parse_args()

    if args.print_dir:
        print(AGENT_DIR)
        return

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    server, _ = create_server(
        host=args.host,
        port=args.port,
        node_name=args.node_name,
        serial_port=args.serial_port,
        led_pin=args.led_pin,
        mock=args.mock,
        baudrate=args.baud,
    )
    logger.info("Starting Raspberry Pi Zero 2 W CN105 Agent '%s' on %s:%d", args.node_name, args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down agent...")
        server.server_close()


if __name__ == "__main__":
    main()
