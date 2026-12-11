"""Command-line tests for the Raspberry Pi agent: the serial speed, the removed switch option and a leftover variable.

The serial speed is `--baud` or `RPI_AGENT_BAUD`, 2400 by default; 2400 and 9600 are accepted and anything else
stops the agent at start with a message naming both. The design has no physical switch, so the agent has no
`--button-pin` option and never reads `RPI_AGENT_BUTTON_PIN`, which an agent unit installed by version 0.1.2
still sets. Only the standard library is needed.

Run with `python -m unittest discover -s tests/pi_standalone -v` from the repository root.
"""

from __future__ import annotations

import argparse
import contextlib
import http.client
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Dict, Optional
from unittest.mock import patch

_SRC_DIR: Path = Path(__file__).resolve().parents[2] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from ac_control.rpi_agent import server as server_module  # noqa: E402
from ac_control.rpi_agent.ota import AGENT_DIR  # noqa: E402


class SwitchOptionTests(unittest.TestCase):
    """`--button-pin` is gone; `RPI_AGENT_BUTTON_PIN` is not read at all."""

    def test_button_pin_option_is_rejected(self) -> None:
        """Argparse refuses the old option with exit status 2 and names it."""
        stderr: io.StringIO = io.StringIO()
        with (
            patch.object(sys, "argv", ["rpi_agent.server", "--button-pin", "27", "--print-dir"]),
            contextlib.redirect_stderr(stderr),
            self.assertRaises(SystemExit) as ctx,
        ):
            server_module.main()
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("unrecognized arguments: --button-pin 27", stderr.getvalue())

    def test_leftover_button_pin_variable_is_never_read(self) -> None:
        """Even a value that is not a number cannot stop the agent: the variable is simply not read."""
        stdout: io.StringIO = io.StringIO()
        with (
            patch.dict(os.environ, {"RPI_AGENT_BUTTON_PIN": "not-a-pin"}),
            patch.object(sys, "argv", ["rpi_agent.server", "--print-dir"]),
            contextlib.redirect_stdout(stdout),
        ):
            server_module.main()
        self.assertEqual(Path(stdout.getvalue().strip()), AGENT_DIR)


class FakeServer:
    """Stand-in for the HTTP server `main()` starts: serving stops at once, as after Ctrl+C."""

    def serve_forever(self) -> None:
        """Stop at once.

        Raises:
            KeyboardInterrupt: Always, so `main()` shuts down and returns.

        """
        raise KeyboardInterrupt

    def server_close(self) -> None:
        """Do nothing."""


class SerialSpeedOptionTests(unittest.TestCase):
    """`--baud` and `RPI_AGENT_BAUD`: 2400 by default, 9600 when asked for, anything else refused at start."""

    def run_main(self, argv: list[str], env: Dict[str, str]) -> Dict[str, Any]:
        """Run `main()` with the given arguments and environment and return what it passed to `create_server`.

        Args:
            argv: Command-line arguments after the program name.
            env: Environment variables to set (`RPI_AGENT_BAUD` is removed first).

        Returns:
            The keyword arguments `create_server` received.

        """
        calls: list[Dict[str, Any]] = []

        def fake_create_server(**kwargs: Any) -> tuple[FakeServer, None]:
            """Record the arguments instead of starting an agent.

            Args:
                **kwargs: The arguments `main()` passes.

            Returns:
                A server that stops at once, and no runtime.

            """
            calls.append(kwargs)
            return FakeServer(), None

        environ: Dict[str, str] = {k: v for k, v in os.environ.items() if k != "RPI_AGENT_BAUD"}
        environ.update(env)
        with (
            patch.dict(os.environ, environ, clear=True),
            patch.object(sys, "argv", ["rpi_agent.server", *argv]),
            patch.object(server_module, "create_server", fake_create_server),
            patch.object(server_module.logging, "basicConfig"),
        ):
            server_module.main()
        self.assertEqual(len(calls), 1)
        return calls[0]

    def refused(self, argv: list[str], env: Dict[str, str]) -> str:
        """Run `main()` expecting argparse to refuse the speed, and return its message.

        Args:
            argv: Command-line arguments after the program name.
            env: Environment variables to set.

        Returns:
            What argparse wrote to stderr.

        """
        stderr: io.StringIO = io.StringIO()
        environ: Dict[str, str] = {k: v for k, v in os.environ.items() if k != "RPI_AGENT_BAUD"}
        environ.update(env)

        def must_not_start(**kwargs: Any) -> None:
            """Fail instead of starting a real agent, should the speed be accepted.

            Args:
                **kwargs: The arguments `main()` passes.

            Raises:
                AssertionError: Always.

            """
            raise AssertionError(f"the agent was started with {kwargs!r}")

        with (
            patch.dict(os.environ, environ, clear=True),
            patch.object(sys, "argv", ["rpi_agent.server", *argv]),
            patch.object(server_module, "create_server", must_not_start),
            contextlib.redirect_stderr(stderr),
            self.assertRaises(SystemExit) as ctx,
        ):
            server_module.main()
        self.assertEqual(ctx.exception.code, 2)
        return stderr.getvalue()

    def test_2400_by_default(self) -> None:
        """Without the option or the variable, the agent is created at 2400 baud."""
        self.assertEqual(self.run_main([], {})["baudrate"], 2400)

    def test_the_variable_and_the_option(self) -> None:
        """`RPI_AGENT_BAUD=9600` gives 9600; `--baud` wins over the variable; `--baud 9600` alone gives 9600."""
        self.assertEqual(self.run_main([], {"RPI_AGENT_BAUD": "9600"})["baudrate"], 9600)
        self.assertEqual(self.run_main(["--baud", "2400"], {"RPI_AGENT_BAUD": "9600"})["baudrate"], 2400)
        self.assertEqual(self.run_main(["--baud", "9600"], {})["baudrate"], 9600)
        self.assertEqual(self.run_main([], {"RPI_AGENT_BAUD": " 9600 "})["baudrate"], 9600)

    def test_another_speed_on_the_command_line_is_refused(self) -> None:
        """`--baud 4800`: exit status 2 and a message that names both accepted speeds, even with `--print-dir`."""
        message: str = self.refused(["--baud", "4800", "--print-dir"], {})
        self.assertIn("argument --baud: the CN105 serial speed must be 2400 or 9600 baud, not '4800'", message)

    def test_another_speed_in_the_variable_is_refused(self) -> None:
        """`RPI_AGENT_BAUD=115200`: the same refusal, and the message names the variable."""
        message: str = self.refused([], {"RPI_AGENT_BAUD": "115200"})
        self.assertIn("must be 2400 or 9600 baud, not '115200'", message)
        self.assertIn("RPI_AGENT_BAUD environment variable", message)

    def test_parse_baud_rate(self) -> None:
        """Only the two speeds, written as plain ASCII digits (spaces around allowed); everything else is refused."""
        self.assertEqual(
            [server_module.parse_baud_rate(text) for text in ("2400", "9600", " 2400\n")], [2400, 9600, 2400]
        )
        for text in (
            "4800",
            "1200",
            "",
            "abc",
            "9600.0",
            "+9600",
            "-2400",
            "0x960",
            "\u0669\u0666\u0660\u0660",
            "024OO",
        ):
            with self.subTest(text=text), self.assertRaises(argparse.ArgumentTypeError):
                server_module.parse_baud_rate(text)


def start_agent_process(env: Dict[str, str], log_path: Path, cwd: str) -> tuple[subprocess.Popen[bytes], int]:
    """Start `python -m ac_control.rpi_agent.server` in mock mode on a free local port.

    Args:
        env: Extra environment variables.
        log_path: File that receives the process's stdout and stderr.
        cwd: Working directory.

    Returns:
        The process and its port.

    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = int(probe.getsockname()[1])
    full_env: Dict[str, str] = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(_SRC_DIR),
        "PYTHONDONTWRITEBYTECODE": "1",
        "RPI_AGENT_HOST": "127.0.0.1",
        "RPI_AGENT_PORT": str(port),
        "RPI_AGENT_LED_PIN": "17",
        "RPI_AGENT_MOCK": "1",
        **env,
    }
    with log_path.open("wb") as log:
        proc: subprocess.Popen[bytes] = subprocess.Popen(  # nosec B603
            [sys.executable, "-m", "ac_control.rpi_agent.server"],
            cwd=cwd,
            env=full_env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    return proc, port


def wait_for_health(
    test: unittest.TestCase, proc: subprocess.Popen[bytes], port: int, log_path: Path
) -> Dict[str, Any]:
    """Poll `/api/health` until the agent answers, failing the test if it exits or takes over 20 s.

    Args:
        test: The running test.
        proc: The agent process.
        port: Its port.
        log_path: Its log, shown when it fails.

    Returns:
        The health reply.

    """
    health: Optional[Dict[str, Any]] = None
    deadline: float = time.monotonic() + 20.0
    while health is None:
        test.assertIsNone(proc.poll(), log_path.read_text(encoding="utf-8"))
        test.assertLess(time.monotonic(), deadline, log_path.read_text(encoding="utf-8"))
        conn: http.client.HTTPConnection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            conn.request("GET", "/api/health")
            resp: http.client.HTTPResponse = conn.getresponse()
            test.assertEqual(resp.status, 200)
            health = json.loads(resp.read().decode("utf-8"))
        except OSError:
            time.sleep(0.1)
        finally:
            conn.close()
    return health


def stop(proc: subprocess.Popen[bytes]) -> None:
    """End the agent process.

    Args:
        proc: The agent process.

    """
    proc.terminate()
    try:
        proc.wait(5.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(5.0)


class SerialSpeedProcessTests(unittest.TestCase):
    """The agent as systemd starts it: the speed from `RPI_AGENT_BAUD`, reported by `/api/health`, or a refusal."""

    def test_the_variable_reaches_the_running_agent(self) -> None:
        """`RPI_AGENT_BAUD=9600`: the agent starts and its health reply says 9600."""
        with tempfile.TemporaryDirectory() as tmp:
            log_path: Path = Path(tmp) / "agent.log"
            proc, port = start_agent_process({"RPI_AGENT_BAUD": "9600"}, log_path, tmp)
            try:
                health: Dict[str, Any] = wait_for_health(self, proc, port, log_path)
            finally:
                stop(proc)
        self.assertEqual(health["baudrate"], 9600)

    def test_a_bad_value_stops_the_agent_at_start(self) -> None:
        """`RPI_AGENT_BAUD=4800`: the process exits with status 2 and the journal says why."""
        with tempfile.TemporaryDirectory() as tmp:
            log_path: Path = Path(tmp) / "agent.log"
            proc, _ = start_agent_process({"RPI_AGENT_BAUD": "4800"}, log_path, tmp)
            try:
                code: int = proc.wait(20.0)
            finally:
                stop(proc)
            journal: str = log_path.read_text(encoding="utf-8")
        self.assertEqual(code, 2, journal)
        self.assertIn("the CN105 serial speed must be 2400 or 9600 baud, not '4800'", journal)


class OldUnitEnvironmentTests(unittest.TestCase):
    """An agent started with the environment of a 0.1.2 unit file serves requests normally."""

    def test_agent_starts_with_the_old_units_button_pin_line(self) -> None:
        """`Environment="RPI_AGENT_BUTTON_PIN=27"` left in the unit: the agent starts and reports the LED only."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            port: int = int(probe.getsockname()[1])
        env: Dict[str, str] = {
            "PATH": os.environ.get("PATH", ""),
            "PYTHONPATH": str(_SRC_DIR),
            "PYTHONDONTWRITEBYTECODE": "1",
            "RPI_AGENT_HOST": "127.0.0.1",
            "RPI_AGENT_PORT": str(port),
            "RPI_AGENT_LED_PIN": "17",
            "RPI_AGENT_BUTTON_PIN": "27",
            "RPI_AGENT_MOCK": "1",
        }
        with tempfile.TemporaryDirectory() as tmp:
            log_path: Path = Path(tmp) / "agent.log"
            with log_path.open("wb") as log:
                proc: subprocess.Popen[bytes] = subprocess.Popen(  # nosec B603
                    [sys.executable, "-m", "ac_control.rpi_agent.server"],
                    cwd=tmp,
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
            try:
                health: Dict[str, Any] = {}
                deadline: float = time.monotonic() + 20.0
                while not health:
                    self.assertIsNone(proc.poll(), log_path.read_text(encoding="utf-8"))
                    self.assertLess(time.monotonic(), deadline, log_path.read_text(encoding="utf-8"))
                    conn: http.client.HTTPConnection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                    try:
                        conn.request("GET", "/api/health")
                        resp: http.client.HTTPResponse = conn.getresponse()
                        self.assertEqual(resp.status, 200)
                        health = json.loads(resp.read().decode("utf-8"))
                    except OSError:
                        time.sleep(0.1)
                    finally:
                        conn.close()
            finally:
                proc.terminate()
                try:
                    proc.wait(5.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(5.0)
            journal: str = log_path.read_text(encoding="utf-8")
        self.assertEqual(health["gpio"], {"led_pin": 17, "led_state": False, "mock_mode": True})
        self.assertIn("GPIO initialized in MOCK mode (LED=GPIO17)", journal)
        self.assertNotIn("button", journal.lower())


if __name__ == "__main__":
    unittest.main()
