"""HTTP hardening, input validation and restart tests for the Raspberry Pi agent.

Every server binds 127.0.0.1 on a free port and uses a temporary OTA target directory. The
function that really ends or re-executes the process is replaced in every test, so no test can
terminate or re-execute the test runner. Only the standard library is needed.

Run with `python -m unittest discover -s tests/pi_standalone -v` from the repository root.
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import MagicMock, patch

_SRC_DIR: Path = Path(__file__).resolve().parents[2] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from ac_control.rpi_agent import gpio_controller, ota  # noqa: E402
from ac_control.rpi_agent import server as server_module  # noqa: E402
from ac_control.rpi_agent.ota import AGENT_DIR, compute_agent_version  # noqa: E402
from ac_control.rpi_agent.server import AgentRuntime, create_server, is_allowed_host  # noqa: E402

FOREIGN_ORIGIN: str = "https://other-origin.example"
FOREIGN_HOST: str = "rebind.other-origin.example"
GPIO_LOGGER: str = "ac_control.rpi_agent.gpio_controller"


class RestartRecorder:
    """Stand-in for the function that ends or re-executes the agent process."""

    def __init__(self) -> None:
        """Start with no restart recorded."""
        self.called: threading.Event = threading.Event()
        self.calls: int = 0

    def __call__(self) -> None:
        """Record a restart instead of performing it."""
        self.calls += 1
        self.called.set()


class AgentServerTestCase(unittest.TestCase):
    """Starts an agent on 127.0.0.1 with a free port and a temporary OTA target directory."""

    mock: bool = True

    def gpiozero_stand_in(self) -> Optional[types.ModuleType]:
        """Return the gpiozero module a hardware-mode agent sees.

        Returns:
            None by default, so the import fails and the agent falls back to virtual GPIO.

        """
        return None

    def setUp(self) -> None:
        """Start the agent; real restarts are replaced by a recorder for the whole test."""
        self.restarts: RestartRecorder = RestartRecorder()
        # create=True keeps the guard harmless when these tests are pointed at older agent code.
        self.enterContext(patch.object(ota, "_restart_process", self.restarts, create=True))
        tmp: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.tmp_dir: Path = Path(self.enterContext(tmp))
        self.ota_dir: Path = self.tmp_dir / "agent"
        self.ota_dir.mkdir()
        if not self.mock:
            # No pyserial, and by default no GPIO library: the agent stays in hardware mode with the link down.
            self.enterContext(patch.dict(sys.modules, {"gpiozero": self.gpiozero_stand_in(), "serial": None}))
        self.server, self.runtime = self.start_server()

    def start_server(self) -> Tuple[Any, AgentRuntime]:
        """Create and start a server bound to a free local port.

        Returns:
            The server and its runtime.

        """
        server, runtime = create_server(
            host="127.0.0.1",
            port=0,
            node_name="test-agent",
            serial_port=str(self.tmp_dir / "no-such-uart"),
            mock=self.mock,
            ota_target_dir=self.ota_dir,
        )
        thread: threading.Thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, runtime

    @property
    def port(self) -> int:
        """Return the port of the server started in `setUp`.

        Returns:
            TCP port.

        """
        return self.server.server_port

    def request(
        self,
        method: str,
        path: str,
        body: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
        port: Optional[int] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        """Send a request with exactly the given headers and return the status and decoded JSON body.

        A `Host` header naming 127.0.0.1 is added unless `headers` sets one; `Content-Length` is added
        for a body unless `headers` sets framing headers itself.

        Args:
            method: HTTP method.
            path: Request path.
            body: Raw request body, or None for no body.
            headers: Request headers.
            port: Server port (default: the test server).

        Returns:
            Tuple of status code and parsed JSON body.

        """
        target_port: int = port or self.port
        all_headers: Dict[str, str] = {"Host": f"127.0.0.1:{target_port}"}
        all_headers.update(headers or {})
        if body is not None and "Content-Length" not in all_headers and "Transfer-Encoding" not in all_headers:
            all_headers["Content-Length"] = str(len(body))
        conn: http.client.HTTPConnection = http.client.HTTPConnection("127.0.0.1", target_port, timeout=5)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for name, value in all_headers.items():
                conn.putheader(name, value)
            conn.endheaders(body)
            resp: http.client.HTTPResponse = conn.getresponse()
            raw: bytes = resp.read()
            self.assertEqual(resp.getheader("Content-Type"), "application/json; charset=utf-8", raw)
            return resp.status, json.loads(raw.decode("utf-8"))
        finally:
            conn.close()

    def post_json(self, path: str, data: Any, headers: Optional[Dict[str, str]] = None) -> Tuple[int, Dict[str, Any]]:
        """POST a JSON document as the WebUI client does.

        Args:
            path: Request path.
            data: JSON-serialisable body.
            headers: Extra headers.

        Returns:
            Tuple of status code and parsed JSON body.

        """
        all_headers: Dict[str, str] = {"Content-Type": "application/json"}
        all_headers.update(headers or {})
        return self.request("POST", path, json.dumps(data).encode("utf-8"), all_headers)


class CrossOriginTests(AgentServerTestCase):
    """Browsers cannot drive the agent: Origin, media type and Host are checked."""

    def test_post_with_origin_header_is_refused(self) -> None:
        """Any POST carrying Origin (including "null" from forms and sandboxed frames) gets 403 and changes nothing."""
        for origin in (FOREIGN_ORIGIN, "null", f"http://127.0.0.1:{self.port}"):
            with self.subTest(origin=origin):
                status, body = self.post_json("/api/state", {"power": "ON"}, {"Origin": origin})
                self.assertEqual(status, 403)
                self.assertIn("Origin", body["error"])
                status, body = self.request("POST", "/api/toggle", headers={"Origin": origin})
                self.assertEqual(status, 403)
        status, body = self.post_json(
            "/api/ota/update",
            {"files": {"__init__.py": '"""x."""\n'}, "restart": True},
            {"Origin": FOREIGN_ORIGIN},
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.runtime.cn105.state.power, "OFF")
        self.assertEqual(list(self.ota_dir.iterdir()), [])
        self.assertEqual(self.restarts.calls, 0)

    def test_simple_request_media_types_are_refused(self) -> None:
        """Bodies a browser can send without a preflight (text/plain, forms) get 415."""
        ota_body: bytes = json.dumps({"files": {"__init__.py": '"""x."""\n'}, "restart": True}).encode("utf-8")
        for content_type in (
            "text/plain;charset=UTF-8",
            "application/x-www-form-urlencoded",
            "multipart/form-data; boundary=x",
            None,
        ):
            headers: Dict[str, str] = {} if content_type is None else {"Content-Type": content_type}
            with self.subTest(content_type=content_type):
                status, body = self.request("POST", "/api/toggle", b"{}", headers)
                self.assertEqual(status, 415)
                self.assertIn("application/json", body["error"])
                status, _ = self.request("POST", "/api/ota/update", ota_body, headers)
                self.assertEqual(status, 415)
        self.assertEqual(self.runtime.cn105.state.power, "OFF")
        self.assertEqual(list(self.ota_dir.iterdir()), [])

    def test_json_media_type_with_charset_and_bodyless_post_are_accepted(self) -> None:
        """`application/json; charset=utf-8` passes, and so does a POST with no body (the WebUI's POWER toggle)."""
        status, body = self.request(
            "POST",
            "/api/state",
            b'{"power": "ON"}',
            {"Content-Type": "Application/JSON; charset=utf-8"},
        )
        self.assertEqual((status, body["state"]["power"]), (200, "ON"))
        # urllib sends `Content-Length: 0` and no Content-Type for POST without data.
        status, body = self.request("POST", "/api/toggle", headers={"Content-Length": "0"})
        self.assertEqual((status, body["state"]["power"]), (200, "OFF"))
        status, body = self.request("POST", "/api/toggle")
        self.assertEqual((status, body["state"]["power"]), (200, "ON"))

    def test_foreign_host_header_is_refused(self) -> None:
        """A DNS-rebinding Host gets 403 for reads and writes, naming RPI_AGENT_ALLOWED_HOSTS."""
        for host in (FOREIGN_HOST, f"{FOREIGN_HOST}:8081", f"{FOREIGN_HOST}."):
            with self.subTest(host=host):
                status, body = self.request("GET", "/api/health", headers={"Host": host})
                self.assertEqual(status, 403)
                self.assertIn("RPI_AGENT_ALLOWED_HOSTS", body["error"])
                status, body = self.post_json("/api/state", {"power": "ON"}, {"Host": host})
                self.assertEqual(status, 403)
        self.assertEqual(self.runtime.cn105.state.power, "OFF")

    def test_allowed_hosts_environment_variable(self) -> None:
        """Names listed in RPI_AGENT_ALLOWED_HOSTS are accepted; others still are not."""
        with patch.dict(os.environ, {"RPI_AGENT_ALLOWED_HOSTS": " ac-den.example.net , other.example "}):
            status, _ = self.request("GET", "/api/health", headers={"Host": "AC-Den.example.net:8081"})
            self.assertEqual(status, 200)
            status, _ = self.request("GET", "/api/health", headers={"Host": FOREIGN_HOST})
            self.assertEqual(status, 403)

    def test_local_host_names_are_accepted(self) -> None:
        """IP literals, localhost, single labels and LAN suffixes are what units.yaml uses."""
        for host in (
            f"127.0.0.1:{self.port}",
            "192.168.1.40",
            "[::1]:8081",
            "localhost:8081",
            "ac-living-room",
            "ac-living-room.local",
            "ac-living-room.lan:8081",
            "pi.home",
            "pi.home.arpa",
            "pi.internal",
            "pi.localdomain.",
        ):
            with self.subTest(host=host):
                status, _ = self.request("GET", "/api/health", headers={"Host": host})
                self.assertEqual(status, 200)

    def test_is_allowed_host_function(self) -> None:
        """The host rule on its own, including a missing header."""
        self.assertTrue(is_allowed_host(None))
        self.assertTrue(is_allowed_host("10.0.0.7:8081"))
        self.assertTrue(is_allowed_host("[fe80::1]"))
        self.assertFalse(is_allowed_host("evil.example"))
        self.assertFalse(is_allowed_host("pi.lan.evil.example"))
        self.assertFalse(is_allowed_host("[::1"))
        self.assertTrue(is_allowed_host("evil.example", "x.example,evil.example"))


class RequestBodyTests(AgentServerTestCase):
    """Body framing and size limits."""

    def test_body_above_one_mebibyte_gets_413(self) -> None:
        """A body over 1 MiB is refused before it is read; exactly 1 MiB is still accepted."""
        prefix: bytes = b'{"power": "ON"}'
        exact: bytes = prefix + b" " * (server_module.MAX_BODY_BYTES - len(prefix))
        too_big: bytes = exact + b" "
        status, body = self.request("POST", "/api/state", too_big, {"Content-Type": "application/json"})
        self.assertEqual(status, 413)
        self.assertFalse(body["ok"])
        self.assertEqual(self.runtime.cn105.state.power, "OFF")
        status, body = self.request("POST", "/api/state", exact, {"Content-Type": "application/json"})
        self.assertEqual((status, body["state"]["power"]), (200, "ON"))

    def test_announced_huge_body_is_refused_without_reading_it(self) -> None:
        """A Content-Length of 300 MB gets 413 at once although no body bytes are sent."""
        started: float = time.monotonic()
        status, _ = self.request(
            "POST",
            "/api/state",
            None,
            {"Content-Type": "application/json", "Content-Length": str(300 * 1024 * 1024)},
        )
        self.assertEqual(status, 413)
        self.assertLess(time.monotonic() - started, 4.0)

    def test_bad_framing_is_refused(self) -> None:
        """Negative or malformed Content-Length gets 400 and chunked bodies get 411; nothing is sent to the unit."""
        for length in ("-5", "abc", "1_0", "+3"):
            with self.subTest(length=length):
                status, body = self.request(
                    "POST", "/api/state", b"{}", {"Content-Type": "application/json", "Content-Length": length}
                )
                self.assertEqual(status, 400)
                self.assertIn("Content-Length", body["error"])
        status, _ = self.request(
            "POST",
            "/api/toggle",
            b"2\r\n{}\r\n0\r\n\r\n",
            {"Content-Type": "application/json", "Transfer-Encoding": "chunked"},
        )
        self.assertEqual(status, 411)
        self.assertEqual(self.runtime.cn105.state.power, "OFF")


class SettingsValidationTests(AgentServerTestCase):
    """Every bad settings request gets a JSON 400 and never a dropped connection."""

    def test_invalid_settings_get_400(self) -> None:
        """Wrong types, unknown values, non-finite or huge numbers, and bodies with no known field."""
        huge_int: str = "1" + "0" * 400
        bad_bodies: Dict[str, bytes] = {
            "power int": b'{"power": 1}',
            "power bool": b'{"power": true}',
            "mode list": b'{"mode": ["COOL"]}',
            "mode unknown": b'{"mode": "INVALID"}',
            "fan int": b'{"fan_speed": 2}',
            "vane dict": b'{"vane": {"a": 1}}',
            "wide vane unknown": b'{"wide_vane": "up"}',
            "temp Infinity": b'{"target_temp": Infinity}',
            "temp -Infinity": b'{"target_temp": -Infinity}',
            "temp NaN": b'{"target_temp": NaN}',
            "temp 1e999": b'{"target_temp": 1e999}',
            "temp 401 digits": ('{"target_temp": ' + huge_int + "}").encode("ascii"),
            "temp bool": b'{"target_temp": true}',
            "temp string": b'{"target_temp": "22"}',
            "empty object": b"{}",
            "unknown key only": b'{"temperature": 20}',
            "only nulls": b'{"power": null, "mode": null}',
            "list body": b'["power", "ON"]',
            "invalid json": b'{"power": ',
            "invalid utf-8": b'{"power": "\xff"}',
        }
        for name, raw in bad_bodies.items():
            with self.subTest(name):
                status, body = self.request("POST", "/api/state", raw, {"Content-Type": "application/json"})
                self.assertEqual(status, 400, body)
                self.assertIsInstance(body["error"], str)
        self.assertEqual(self.runtime.cn105.state.power, "OFF")
        self.assertEqual(self.runtime.cn105.state.target_temp, 22.0)

    def test_out_of_range_temperatures_are_clamped(self) -> None:
        """Clamping to 16-31 C is intended behaviour, for ints and floats alike."""
        for requested, expected in ((100, 31.0), (-40, 16.0), (1e308, 31.0), (20.26, 20.5)):
            with self.subTest(requested=requested):
                status, body = self.post_json("/api/state", {"target_temp": requested})
                self.assertEqual((status, body["state"]["target_temp"]), (200, expected))

    def test_unexpected_exceptions_get_json_500(self) -> None:
        """A bug inside a handler is answered with a JSON 500 instead of a dropped connection."""
        with patch.object(self.runtime.cn105, "apply_settings", side_effect=RuntimeError("boom")):
            status, body = self.post_json("/api/state", {"power": "ON"})
        self.assertEqual(status, 500)
        self.assertIn("boom", body["error"])
        with patch.object(server_module, "get_system_info", side_effect=OSError("disk gone")):
            status, body = self.request("GET", "/api/health")
        self.assertEqual(status, 500)
        self.assertIn("disk gone", body["error"])
        status, _ = self.request("GET", "/api/health")
        self.assertEqual(status, 200)

    def test_restart_flag_must_be_boolean(self) -> None:
        """`"restart": "false"` is a 400, not a truthy string; nothing is written."""
        for value in ("false", 0, None, [True]):
            with self.subTest(value=value):
                status, body = self.post_json(
                    "/api/ota/update", {"files": {"__init__.py": '"""x."""\n'}, "restart": value}
                )
                self.assertEqual(status, 400)
                self.assertIn("restart", body["error"])
        self.assertEqual(list(self.ota_dir.iterdir()), [])


class ConcurrencyTests(AgentServerTestCase):
    """One stalled client cannot block the API (threaded server, per-connection timeout)."""

    def _health_status(self) -> int:
        """Fetch /api/health with a 2 s client timeout.

        Returns:
            HTTP status code.

        """
        conn: http.client.HTTPConnection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
        try:
            conn.request("GET", "/api/health")
            return conn.getresponse().status
        finally:
            conn.close()

    def test_idle_connection_does_not_block_other_clients(self) -> None:
        """A connection that sends nothing, and one that stalls mid-body, leave the API responsive."""
        idle: socket.socket = socket.create_connection(("127.0.0.1", self.port), timeout=2)
        self.addCleanup(idle.close)
        stalled: socket.socket = socket.create_connection(("127.0.0.1", self.port), timeout=2)
        self.addCleanup(stalled.close)
        stalled.sendall(
            b"POST /api/state HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
            b"Content-Length: 100\r\n\r\n{"
        )
        started: float = time.monotonic()
        self.assertEqual(self._health_status(), 200)
        self.assertEqual(self._health_status(), 200)
        self.assertLess(time.monotonic() - started, 2.0)

    def test_handler_timeout_closes_idle_connections(self) -> None:
        """The handler times out idle sockets (15 s by default; shortened here)."""
        self.assertEqual(self.server.RequestHandlerClass.timeout, 15.0)
        with patch.object(server_module, "REQUEST_TIMEOUT_SECONDS", 0.3):
            short_server, _ = self.start_server()
        self.assertTrue(short_server.daemon_threads)
        idle: socket.socket = socket.create_connection(("127.0.0.1", short_server.server_port), timeout=3)
        self.addCleanup(idle.close)
        started: float = time.monotonic()
        # The server gives up on the request line and closes the socket, so recv sees end-of-file.
        self.assertEqual(idle.recv(1024), b"")
        self.assertLess(time.monotonic() - started, 2.5)


class ErrorResponseTests(AgentServerTestCase):
    """Errors raised by the HTTP base class are JSON too, stalled bodies get a reply, refusals close at once."""

    JSON_TYPE: str = "application/json; charset=utf-8"

    def raw_exchange(self, data: bytes, port: Optional[int] = None) -> Tuple[bytes, float]:
        """Send raw bytes, read until the server closes the connection, and time the exchange.

        Args:
            data: Bytes to send.
            port: Server port (default: the test server).

        Returns:
            Tuple of everything received and the seconds until the server closed the connection.

        """
        sock: socket.socket = socket.create_connection(("127.0.0.1", port or self.port), timeout=5)
        try:
            started: float = time.monotonic()
            sock.sendall(data)
            chunks: list[bytes] = []
            while True:
                chunk: bytes = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
            return b"".join(chunks), time.monotonic() - started
        finally:
            sock.close()

    def test_unsupported_methods_get_json_501(self) -> None:
        """PUT, DELETE, OPTIONS and PATCH get a JSON 501; HEAD gets the same status and headers without a body."""
        for method in ("PUT", "DELETE", "OPTIONS", "PATCH"):
            with self.subTest(method=method):
                status, body = self.request(method, "/api/state")
                self.assertEqual(status, 501)
                self.assertFalse(body["ok"])
                self.assertIn(method, body["error"])
        conn: http.client.HTTPConnection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("HEAD", "/api/health")
            resp: http.client.HTTPResponse = conn.getresponse()
            self.assertEqual(resp.status, 501)
            self.assertEqual(resp.getheader("Content-Type"), self.JSON_TYPE)
            self.assertEqual(resp.read(), b"")
        finally:
            conn.close()

    def test_malformed_request_line_gets_json(self) -> None:
        """A request line the base class cannot parse is answered with a JSON body, not an HTML page."""
        raw, _ = self.raw_exchange(b"GARBAGE\r\n")
        payload: bytes = raw
        # Older CPython releases answer such a line HTTP/0.9-style (body only); newer ones add a status line.
        if raw.startswith(b"HTTP/"):
            head, _, payload = raw.partition(b"\r\n\r\n")
            self.assertTrue(head.startswith(b"HTTP/1.0 400 "), head)
            self.assertIn(b"Content-Type: " + self.JSON_TYPE.encode("ascii"), head)
        body: Dict[str, Any] = json.loads(payload.decode("utf-8"))
        self.assertFalse(body["ok"])
        self.assertIn("Bad request", body["error"])

    def test_body_that_stops_arriving_gets_json_408(self) -> None:
        """A client that declares more body than it sends gets a JSON 408 when the timeout expires, not silence."""
        with patch.object(server_module, "REQUEST_TIMEOUT_SECONDS", 0.3):
            short_server, _ = self.start_server()
        raw, elapsed = self.raw_exchange(
            b"POST /api/state HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
            b"Content-Length: 100\r\n\r\n{",
            port=short_server.server_port,
        )
        head, _, payload = raw.partition(b"\r\n\r\n")
        self.assertTrue(head.startswith(b"HTTP/1.0 408 "), head)
        self.assertIn(b"Content-Type: " + self.JSON_TYPE.encode("ascii"), head)
        self.assertFalse(json.loads(payload.decode("utf-8"))["ok"])
        self.assertLess(elapsed, 2.5)
        self.assertEqual(self.runtime.cn105.state.power, "OFF")

    def test_refused_post_with_a_body_is_closed_at_once(self) -> None:
        """403 and 415 refusals drop the already buffered body instead of waiting on the socket."""
        body: bytes = b'{"power": "ON"}'
        for name, extra in (
            ("origin", b"Content-Type: application/json\r\nOrigin: " + FOREIGN_ORIGIN.encode("ascii") + b"\r\n"),
            ("media type", b"Content-Type: text/plain\r\n"),
        ):
            with self.subTest(name):
                raw, elapsed = self.raw_exchange(
                    b"POST /api/state HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                    + extra
                    + b"Content-Length: "
                    + str(len(body)).encode("ascii")
                    + b"\r\n\r\n"
                    + body
                )
                self.assertRegex(raw.split(b"\r\n", 1)[0], rb"^HTTP/1\.0 (403|415) ")
                self.assertLess(elapsed, 0.4)
        self.assertEqual(self.runtime.cn105.state.power, "OFF")


class HealthAndRestartTests(AgentServerTestCase):
    """/api/health reports running and installed versions; mock agents never restart."""

    def test_health_reports_running_and_installed_versions(self) -> None:
        """installed_version follows the files on disk, running_version the loaded code."""
        status, health = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["running_version"], compute_agent_version(AGENT_DIR))
        self.assertEqual(health["installed_version"], compute_agent_version(self.ota_dir))
        self.assertEqual(health["agent_version"], health["installed_version"])
        self.assertTrue(health["mock_mode"])
        self.assertTrue(health["connected"])
        self.assertEqual(health["link_error"], "")

        status, result = self.post_json(
            "/api/ota/update", {"files": {"__init__.py": '"""Changed."""\n'}, "restart": False}
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["running_version"], health["running_version"])
        status, after = self.request("GET", "/api/health")
        self.assertEqual(after["installed_version"], result["new_version"])
        self.assertNotEqual(after["installed_version"], after["running_version"])
        status, state = self.request("GET", "/api/state")
        self.assertEqual(state["running_version"], health["running_version"])
        self.assertEqual(state["installed_version"], result["new_version"])

    def test_mock_agent_skips_restart_and_says_why(self) -> None:
        """Requested mock mode skips restart_agent and OTA restarts, with restart_skipped_reason."""
        with (
            patch.object(server_module, "schedule_self_restart") as server_restart,
            patch.object(ota, "schedule_self_restart") as ota_restart,
        ):
            status, body = self.post_json("/api/system/action", {"action": "restart_agent"})
            self.assertEqual(status, 200)
            self.assertFalse(body["restarting"])
            self.assertIn("mock", body["restart_skipped_reason"])
            status, body = self.post_json("/api/ota/update", {"files": {"__init__.py": '"""x."""\n'}, "restart": True})
            self.assertEqual(status, 200)
            self.assertFalse(body["restarting"])
            self.assertIn("mock", body["restart_skipped_reason"])
            status, body = self.post_json("/api/ota/update", {"files": {"__init__.py": '"""y."""\n'}, "restart": False})
            self.assertEqual(body["restart_skipped_reason"], ota.NOT_REQUESTED_RESTART_SKIPPED_REASON)
        server_restart.assert_not_called()
        ota_restart.assert_not_called()
        self.assertEqual(self.restarts.calls, 0)


class HardwareModeRestartTests(AgentServerTestCase):
    """Without --mock, a dead UART no longer turns the agent into the simulator, so restarts happen."""

    mock = False

    def test_restart_agent_restarts_when_uart_is_unavailable(self) -> None:
        """restart_agent schedules the restart (recorded, not performed) even though the UART cannot be opened."""
        status, health = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertFalse(health["mock_mode"])
        self.assertFalse(health["connected"])
        self.assertIn("no-such-uart", health["link_error"])
        self.assertTrue(health["gpio"]["mock_mode"])

        status, body = self.post_json("/api/system/action", {"action": "restart_agent"})
        self.assertEqual(status, 200)
        self.assertTrue(body["restarting"])
        self.assertEqual(body["restart_skipped_reason"], "")
        self.assertTrue(self.restarts.called.wait(3.0))

    def test_ota_restart_is_scheduled_when_uart_is_unavailable(self) -> None:
        """An OTA push with restart true reports restarting true on a hardware-mode agent."""
        status, body = self.post_json("/api/ota/update", {"files": {"__init__.py": '"""x."""\n'}, "restart": True})
        self.assertEqual(status, 200)
        self.assertTrue(body["restarting"])
        self.assertEqual(body["restart_skipped_reason"], "")
        self.assertTrue(self.restarts.called.wait(3.0))


LED_TEST_PATH: str = "/api/led/test"


class RecordingLED:
    """Stand-in for gpiozero's `LED` that records each call."""

    def __init__(self, pin: int, log: List[str]) -> None:
        """Remember the pin and the shared call log.

        Args:
            pin: BCM pin number.
            log: Receives `"on"`, `"off"` and `"toggle"`.

        """
        self.pin: int = pin
        self.log: List[str] = log

    def on(self) -> None:
        """Record that the LED was switched on."""
        self.log.append("on")

    def off(self) -> None:
        """Record that the LED was switched off."""
        self.log.append("off")

    def toggle(self) -> None:
        """Record that the LED was inverted."""
        self.log.append("toggle")


class LedTestMockModeTests(AgentServerTestCase):
    """`POST /api/led/test` on an agent started with --mock: nothing is driven, and the reply says why."""

    def test_reply_names_requested_mock_mode(self) -> None:
        """A bodiless POST gets 200 at once with `driven` false and the mock reason."""
        with patch.object(gpio_controller, "LED_TEST_ON_SECONDS", 5.0):
            started: float = time.monotonic()
            status, body = self.request("POST", LED_TEST_PATH)
            elapsed: float = time.monotonic() - started
        self.assertEqual(status, 200)
        self.assertEqual(
            body,
            {
                "ok": True,
                "led_pin": 17,
                "blinks": 0,
                "driven": False,
                "led_state": False,
                "gpio_mock_mode": True,
                "led_test_skipped_reason": (
                    "mock mode was requested (--mock or RPI_AGENT_MOCK), so no real LED was driven"
                ),
            },
        )
        self.assertLess(elapsed, 2.0)

    def test_led_test_is_not_a_system_action_and_not_a_get(self) -> None:
        """Only `POST /api/led/test` runs it: the system action answers 400, a GET 404 like GET /api/toggle."""
        with patch.object(self.runtime, "run_led_test", wraps=self.runtime.run_led_test) as run:
            status, body = self.post_json("/api/system/action", {"action": "led_test"})
            self.assertEqual(status, 400)
            self.assertIn("led_test", body["error"])
            for path in (LED_TEST_PATH, "/api/toggle"):
                with self.subTest(path=path):
                    status, body = self.request("GET", path)
                    self.assertEqual((status, body), (404, {"error": "Not found"}))
            run.assert_not_called()


class LedTestFallbackTests(AgentServerTestCase):
    """`POST /api/led/test` after the gpiozero fallback: a provisioning fault, named in the reply."""

    mock = False

    def test_reply_names_the_gpiozero_fallback(self) -> None:
        """Without a usable gpiozero the reply comes at once with `driven` false and the fallback reason."""
        status, body = self.request("POST", LED_TEST_PATH, headers={"Content-Length": "0"})
        self.assertEqual(status, 200)
        self.assertEqual(
            body,
            {
                "ok": True,
                "led_pin": 17,
                "blinks": 0,
                "driven": False,
                "led_state": False,
                "gpio_mock_mode": True,
                "led_test_skipped_reason": (
                    "gpiozero hardware unavailable (see the journal), so virtual GPIO is in use and no real LED "
                    "was driven"
                ),
            },
        )


class LedTestDrivenTests(AgentServerTestCase):
    """`POST /api/led/test` on a hardware-mode agent whose gpiozero works (an LED-only stand-in)."""

    mock = False

    def gpiozero_stand_in(self) -> Optional[types.ModuleType]:
        """Return a gpiozero offering only `LED`, recording into `self.led_calls`.

        Returns:
            The stand-in module.

        """
        self.led_calls: List[str] = []
        module: types.ModuleType = types.ModuleType("gpiozero")
        calls: List[str] = self.led_calls

        def make_led(pin: int) -> RecordingLED:
            """Create the recording LED.

            Args:
                pin: BCM pin number.

            Returns:
                The stand-in LED.

            """
            return RecordingLED(pin, calls)

        module.__dict__["LED"] = make_led
        return module

    def setUp(self) -> None:
        """Start the agent, forget the LED calls made while it started, and shorten the blinks to nothing."""
        super().setUp()
        # The start-up handshake fails (no UART) and sets the LED to the unit's cached power, OFF.
        self.assertEqual(self.led_calls, ["off"])
        self.led_calls.clear()
        self.enterContext(patch.object(gpio_controller, "LED_TEST_ON_SECONDS", 0.0))
        self.enterContext(patch.object(gpio_controller, "LED_TEST_OFF_SECONDS", 0.0))

    def test_health_reports_a_real_led(self) -> None:
        """The gpio object holds exactly the LED pin, its state and the mock flag."""
        status, health = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["gpio"], {"led_pin": 17, "led_state": False, "mock_mode": False})
        status, state = self.request("GET", "/api/state")
        self.assertEqual(state["gpio"], {"led_pin": 17, "led_state": False, "mock_mode": False})

    def test_bodiless_post_blinks_three_times_and_restores(self) -> None:
        """The reply comes after three blinks and the restore; CN105 is never used."""
        self.runtime.cn105 = MagicMock()
        with self.assertLogs(GPIO_LOGGER, level="INFO") as logs:
            status, body = self.request("POST", LED_TEST_PATH)
        self.assertEqual(status, 200)
        self.assertEqual(
            body,
            {
                "ok": True,
                "led_pin": 17,
                "blinks": 3,
                "driven": True,
                "led_state": False,
                "gpio_mock_mode": False,
                "led_test_skipped_reason": "",
            },
        )
        self.assertEqual(self.led_calls, ["on", "off"] * 3 + ["off"])
        self.assertEqual(
            [(r.levelname, r.getMessage()) for r in logs.records],
            [("INFO", "LED test: blinked GPIO17 3 times, then restored it to OFF")],
        )
        self.assertEqual(self.runtime.cn105.mock_calls, [])

    def test_lit_led_is_lit_again_and_a_json_body_is_ignored(self) -> None:
        """With the unit ON the LED goes off and on three times and ends ON; a JSON object body is ignored."""
        self.runtime.gpio.set_led(True)
        self.led_calls.clear()
        status, body = self.post_json(LED_TEST_PATH, {"blinks": 10})
        self.assertEqual(status, 200)
        self.assertEqual((body["blinks"], body["driven"], body["led_state"]), (3, True, True))
        self.assertEqual(self.led_calls, ["off", "on"] * 3 + ["on"])

    def test_overlapping_requests_run_one_test(self) -> None:
        """A second LED test sent while one is blinking is answered at once with the busy reason; one test runs."""
        first_sleep: threading.Event = threading.Event()
        release: threading.Event = threading.Event()
        self.addCleanup(release.set)

        def hold_first_sleep(seconds: float) -> None:
            """Hold the first test's first sleep until the test releases it; later sleeps return at once.

            Args:
                seconds: Requested duration (not waited).

            """
            if not first_sleep.is_set():
                first_sleep.set()
                release.wait(10.0)

        self.enterContext(patch.object(gpio_controller, "time", types.SimpleNamespace(sleep=hold_first_sleep)))
        first: List[Tuple[int, Dict[str, Any]]] = []
        first_thread: threading.Thread = threading.Thread(
            target=lambda: first.append(self.request("POST", LED_TEST_PATH)), daemon=True
        )
        first_thread.start()
        self.assertTrue(first_sleep.wait(5.0), "the first LED test never started blinking")

        started: float = time.monotonic()
        status, busy = self.request("POST", LED_TEST_PATH)
        elapsed: float = time.monotonic() - started
        self.assertEqual(self.led_calls, ["on"], "the second request moved the LED")
        release.set()
        first_thread.join(5.0)
        self.assertFalse(first_thread.is_alive())

        self.assertEqual(status, 200)
        self.assertEqual(
            busy,
            {
                "ok": True,
                "led_pin": 17,
                "blinks": 0,
                "driven": False,
                "led_state": False,
                "gpio_mock_mode": False,
                "led_test_skipped_reason": "an LED test is already running",
            },
        )
        self.assertLess(elapsed, 2.0)
        self.assertEqual(first[0][0], 200)
        self.assertEqual(
            (first[0][1]["driven"], first[0][1]["blinks"], first[0][1]["led_test_skipped_reason"]), (True, 3, "")
        )
        self.assertEqual(self.led_calls, ["on", "off"] * 3 + ["off"])

    def test_refusals_drive_nothing(self) -> None:
        """Origin (403), a foreign Host (403) and a form media type (415) are refused before the LED moves."""
        refusals: List[Tuple[str, Dict[str, str], Optional[bytes], int]] = [
            ("origin", {"Origin": FOREIGN_ORIGIN}, None, 403),
            ("origin null", {"Origin": "null"}, None, 403),
            ("foreign host", {"Host": FOREIGN_HOST}, None, 403),
            ("form body", {"Content-Type": "application/x-www-form-urlencoded"}, b"a=1", 415),
        ]
        for name, headers, raw, expected in refusals:
            with self.subTest(name):
                status, body = self.request("POST", LED_TEST_PATH, raw, headers)
                self.assertEqual(status, expected)
                self.assertFalse(body["ok"])
        self.assertEqual(self.led_calls, [])


class RestartProcessTests(unittest.TestCase):
    """How the agent restarts itself: no sudo; exit under systemd, re-execute as a module otherwise."""

    def setUp(self) -> None:
        """Replace every way of ending, replacing or spawning a process with mocks."""
        self.exit_mock: MagicMock = self.enterContext(patch.object(ota.os, "_exit"))
        self.execv_mock: MagicMock = self.enterContext(patch.object(ota.os, "execv"))
        self.run_mock: MagicMock = self.enterContext(patch("subprocess.run"))
        self.popen_mock: MagicMock = self.enterContext(patch("subprocess.Popen"))

    def test_exits_under_systemd(self) -> None:
        """With INVOCATION_ID set, the process exits and Restart=always brings it back; no sudo."""
        with patch.dict(os.environ, {"INVOCATION_ID": "0123456789abcdef"}):
            ota._restart_process()
        self.exit_mock.assert_called_once_with(0)
        self.execv_mock.assert_not_called()
        self.run_mock.assert_not_called()
        self.popen_mock.assert_not_called()

    def test_reexecutes_as_module_without_systemd(self) -> None:
        """Without systemd the agent re-executes `<package>.server` as a module with its options."""
        with patch.dict(os.environ), patch.object(sys, "argv", ["/opt/ac-control/rpi_agent/server.py", "--port", "9"]):
            os.environ.pop("INVOCATION_ID", None)
            ota._restart_process()
        self.exit_mock.assert_not_called()
        self.execv_mock.assert_called_once_with(
            sys.executable, [sys.executable, "-m", "ac_control.rpi_agent.server", "--port", "9"]
        )
        self.run_mock.assert_not_called()
        self.popen_mock.assert_not_called()

    def test_schedule_binds_the_restart_function_when_called(self) -> None:
        """A stand-in installed when the restart is scheduled is the one that runs, even after it is removed."""
        recorder: RestartRecorder = RestartRecorder()
        with patch.object(ota, "_restart_process", recorder):
            ota.schedule_self_restart(delay_seconds=0.05)
        self.assertTrue(recorder.called.wait(2.0))
        self.exit_mock.assert_not_called()
        self.execv_mock.assert_not_called()

    def test_restart_waits_for_an_install_in_progress(self) -> None:
        """The process never exits or re-executes while the OTA install lock is held."""
        recorder: RestartRecorder = RestartRecorder()
        with patch.object(ota, "_restart_process", recorder):
            ota._OTA_LOCK.acquire()
            try:
                ota.schedule_self_restart(delay_seconds=0.01)
                self.assertFalse(recorder.called.wait(0.3))
            finally:
                ota._OTA_LOCK.release()
        self.assertTrue(recorder.called.wait(2.0))
        # The lock is free again once a restart attempt returns (here: the recorder did not end the process).
        deadline: float = time.monotonic() + 2.0
        while ota._OTA_LOCK.locked() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(ota._OTA_LOCK.locked())


if __name__ == "__main__":
    unittest.main()
