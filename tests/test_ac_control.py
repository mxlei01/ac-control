"""Automated test suite for CN105 protocol, RPi Zero agent, CLI, config loader, and WebUI."""

from __future__ import annotations

import ast
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
from email.message import Message
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, override_settings

import ac_control
from ac_control.ac_manager.config_loader import sync_from_home_config
from ac_control.ac_manager.models import ACSchedule, ACUnit, CommandLog
from ac_control.rpi_agent.cn105 import (
    PKT_INFO_RESP,
    ACState,
    build_connect_packet,
    build_info_request_packet,
    build_packet,
    build_set_packet,
    parse_info_response,
    verify_packet,
)
from ac_control.rpi_agent.ota import AGENT_DIR, apply_ota_bundle, collect_agent_bundle, compute_agent_version
from ac_control.rpi_agent.server import create_server
from ac_control.webui.settings import _resolve_home_dir


class CN105ProtocolTests(TestCase):
    """Verify binary framing, checksums, and parsing for the Mitsubishi CN105 UART protocol."""

    def test_connect_packet_checksum(self) -> None:
        """CONNECT equals SwiCago HeatPump.h `CONNECT[]` byte for byte (checksum 0xA8)."""
        pkt = build_connect_packet()
        self.assertEqual(pkt, bytes([0xFC, 0x5A, 0x01, 0x30, 0x02, 0xCA, 0x01, 0xA8]))
        self.assertTrue(verify_packet(pkt))
        # MitsubishiCN105ESPHome test_checksum.cpp InfoPacketSettings (commit b24e428): the 0x02 request ends in 0x7B.
        self.assertEqual(build_info_request_packet(0x02), bytes.fromhex("fc42013010" + "02" + "00" * 15 + "7b"))
        corrupted = bytearray(pkt)
        corrupted[5] ^= 0x01
        self.assertFalse(verify_packet(bytes(corrupted)))

    def test_set_packet_encoding(self) -> None:
        """Full SET frames as SwiCago createPacket() lays them out, with literal reference checksums."""
        pkt = build_set_packet(
            power="ON",
            mode="COOL",
            target_temp=22.5,
            fan_speed="QUIET",
            vane="2",
            wide_vane="|",
        )
        # Flags 0x1F/0x01, power ON, COOL, legacy 0x19 (muart celsius_to_setpoint(22.5)), fan QUIET,
        # vane "2", wide vane "|", enhanced 22.5 * 2 + 128 = 0xAD; checksum 0x8D (0xFC minus the byte sum, low byte).
        self.assertEqual(
            pkt.hex(),
            "fc41013010" + "011f010103" + "19" + "0102" + "00" * 5 + "03ad00" + "8d",
        )
        payload = pkt[5:-1]
        self.assertEqual(payload[1], 0x1F)
        self.assertEqual(payload[6:8], b"\x01\x02")

        extended_only = build_set_packet(target_temp=22.5, temp_mode=True)[5:-1]
        self.assertEqual(extended_only[1], 0x04)
        self.assertEqual(extended_only[5], 0x00)
        self.assertEqual(extended_only[14], 0xAD)

        legacy_only = build_set_packet(target_temp=22.5, temp_mode=False)[5:-1]
        self.assertEqual(legacy_only[1], 0x04)
        self.assertEqual(legacy_only[5], 0x19)
        self.assertEqual(legacy_only[14], 0x00)

    def test_parse_info_response_settings_and_room_temp(self) -> None:
        """Settings (0x02) and room temperature (0x03) replies update the state."""
        state = ACState()
        payload_02 = [0x00] * 16
        payload_02[0] = 0x02
        payload_02[3] = 0x01
        payload_02[4] = 0x01
        payload_02[6] = 0x05
        payload_02[7] = 0x07
        payload_02[10] = 0x04
        payload_02[11] = 0x80 | int(round(23.5 * 2))
        pkt_02 = build_packet(PKT_INFO_RESP, payload_02)
        self.assertTrue(parse_info_response(pkt_02, state))
        self.assertEqual(state.power, "ON")
        self.assertEqual(state.mode, "HEAT")
        self.assertEqual(state.target_temp, 23.5)
        self.assertEqual(state.fan_speed, "3")
        self.assertEqual(state.vane, "SWING")
        self.assertEqual(state.wide_vane, ">")

        # Legacy 1 C target temp encoding and i-see sensor mode bit (0x08 + COOL).
        legacy_02 = [0x00] * 16
        legacy_02[0] = 0x02
        legacy_02[3] = 0x01
        legacy_02[4] = 0x08 + 0x03
        legacy_02[5] = 31 - 24
        self.assertTrue(parse_info_response(build_packet(PKT_INFO_RESP, legacy_02), state))
        self.assertEqual(state.mode, "COOL")
        self.assertEqual(state.target_temp, 24.0)

        payload_03 = [0x00] * 16
        payload_03[0] = 0x03
        payload_03[6] = 0x80 | int(round(21.5 * 2))
        pkt_03 = build_packet(PKT_INFO_RESP, payload_03)
        self.assertTrue(parse_info_response(pkt_03, state))
        self.assertEqual(state.room_temp, 21.5)

        legacy_03 = [0x00] * 16
        legacy_03[0] = 0x03
        legacy_03[3] = 13
        self.assertTrue(parse_info_response(build_packet(PKT_INFO_RESP, legacy_03), state))
        self.assertEqual(state.room_temp, 23.0)

        payload_06 = [0x00] * 16
        payload_06[0] = 0x06
        payload_06[4] = 0x01
        self.assertTrue(parse_info_response(build_packet(PKT_INFO_RESP, payload_06), state))
        self.assertTrue(state.operating)


class RPiAgentServerTests(TestCase):
    """Verify the Raspberry Pi Zero 2 W HTTP agent endpoints and GPIO LED state."""

    def setUp(self) -> None:
        """Record agent self-restarts instead of letting one exit or re-execute the test runner."""
        super().setUp()
        self.restarts: int = 0
        self.enterContext(patch("ac_control.rpi_agent.ota._restart_process", self._record_restart, create=True))

    def _record_restart(self) -> None:
        """Count an agent self-restart instead of performing it."""
        self.restarts += 1

    def test_agent_http_server_and_gpio(self) -> None:
        """A mock agent serves health, state, commands and GPIO telemetry over HTTP."""
        server, runtime = create_server(
            host="127.0.0.1",
            port=0,
            node_name="test-pi-zero",
            mock=True,
        )
        port = server.server_port
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            with urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as resp:  # nosec B310
                health = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(health["ok"])
            self.assertEqual(health["node"], "test-pi-zero")

            req = Request(
                f"http://127.0.0.1:{port}/api/state",
                data=json.dumps({"power": "ON", "mode": "COOL", "target_temp": 20.5}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(req, timeout=2) as resp:  # nosec B310
                state_resp = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(state_resp["state"]["power"], "ON")
            self.assertEqual(state_resp["state"]["target_temp"], 20.5)
            self.assertTrue(state_resp["gpio"]["led_state"])

            # The WebUI's POWER toggle posts without a body; urllib then sends Content-Length: 0.
            toggle_req: Request = Request(f"http://127.0.0.1:{port}/api/toggle", method="POST")
            with urlopen(toggle_req, timeout=2) as resp:  # nosec B310
                toggled: dict[str, Any] = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(toggled["state"]["power"], "OFF")
            self.assertEqual(toggled["gpio"], {"led_pin": 17, "led_state": False, "mock_mode": True})
            self.assertEqual(runtime.cn105.state.power, "OFF")

            led_req: Request = Request(f"http://127.0.0.1:{port}/api/led/test", method="POST")
            with urlopen(led_req, timeout=2) as resp:  # nosec B310
                led_test: dict[str, Any] = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(led_test["ok"])
            self.assertFalse(led_test["driven"])
            self.assertTrue(led_test["gpio_mock_mode"])
            self.assertEqual(led_test["blinks"], 0)
            self.assertIn("mock mode was requested", led_test["led_test_skipped_reason"])

            bad_json_req = Request(
                f"http://127.0.0.1:{port}/api/state",
                data=b'["not", "an", "object"]',
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(HTTPError) as bad_ctx:
                urlopen(bad_json_req, timeout=2)  # nosec B310
            self.assertEqual(bad_ctx.exception.code, 400)

            bad_type_req = Request(
                f"http://127.0.0.1:{port}/api/state",
                data=json.dumps({"target_temp": {"invalid": 1}}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(HTTPError) as type_ctx:
                urlopen(bad_type_req, timeout=2)  # nosec B310
            self.assertEqual(type_ctx.exception.code, 400)
        finally:
            server.shutdown()
            server.server_close()

    def test_ota_bundle_syntax_validation_and_http_update(self) -> None:
        """OTA bundles are syntax-checked and installed, directly and over HTTP."""
        bundle = collect_agent_bundle()
        self.assertIn("server.py", bundle["files"])
        self.assertIn("__main__.py", bundle["files"])
        self.assertEqual(bundle["version"], compute_agent_version())

        with tempfile.TemporaryDirectory() as tmp_dir:
            target = Path(tmp_dir)
            result = apply_ota_bundle(bundle["files"], target_dir=target)
            self.assertTrue(result["ok"])
            self.assertEqual(result["new_version"], bundle["version"])
            self.assertTrue((target / "server.py").exists())

            with self.assertRaises(ValueError):
                apply_ota_bundle({"server.py": "def broken(:\n"}, target_dir=target)

            server, _ = create_server(
                host="127.0.0.1",
                port=0,
                node_name="test-ota-node",
                mock=True,
                ota_target_dir=target,
            )
            port = server.server_port
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            try:
                bad_req = Request(
                    f"http://127.0.0.1:{port}/api/ota/update",
                    data=json.dumps({"files": {"server.py": "def invalid_syntax(:\n"}, "restart": False}).encode(
                        "utf-8"
                    ),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(HTTPError) as ctx:
                    urlopen(bad_req, timeout=2)  # nosec B310
                self.assertEqual(ctx.exception.code, 400)

                good_req = Request(
                    f"http://127.0.0.1:{port}/api/ota/update",
                    data=json.dumps({"files": bundle["files"], "restart": False}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(good_req, timeout=2) as resp:  # nosec B310
                    ok_payload = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(ok_payload["ok"])
                self.assertEqual(ok_payload["new_version"], bundle["version"])
            finally:
                server.shutdown()
                server.server_close()

    def test_standalone_rpi_agent_runs_without_ac_control_parent(self) -> None:
        """The agent runs as a top-level `rpi_agent` package without `ac_control`."""
        # Mirrors the lightweight /opt/ac-control/rpi_agent deployment on Raspberry Pi Zero 2 W.
        with tempfile.TemporaryDirectory() as tmp_dir:
            standalone_pkg = Path(tmp_dir) / "rpi_agent"
            shutil.copytree(AGENT_DIR, standalone_pkg, ignore=shutil.ignore_patterns("__pycache__"))
            proc = subprocess.run(  # nosec B603
                [sys.executable, "-m", "rpi_agent.server", "--print-dir"],
                cwd=tmp_dir,
                env={"PATH": os.environ.get("PATH", ""), "PYTHONPATH": tmp_dir},
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(Path(proc.stdout.strip()).resolve(), standalone_pkg.resolve())


class PackageAndHomeDiscoveryTests(TestCase):
    """Verify package metadata and `AC_CONTROL_HOME` resolution for external repos."""

    def test_package_exposes_version_and_agent_dir(self) -> None:
        """The package exposes its version and the agent directory."""
        self.assertTrue(bool(ac_control.__version__))
        self.assertTrue((AGENT_DIR / "server.py").is_file())

    def test_version_fallback_and_installed_metadata_match_pyproject(self) -> None:
        """The hand-typed fallback in `__init__.py` and the installed metadata both give pyproject's version."""
        root: Path = Path(__file__).resolve().parents[1]
        with (root / "pyproject.toml").open("rb") as handle:
            declared: str = tomllib.load(handle)["project"]["version"]
        init: ast.Module = ast.parse((root / "src" / "ac_control" / "__init__.py").read_text("utf-8"))
        fallbacks: list[str] = [
            node.value.value
            for node in ast.walk(init)
            if isinstance(node, ast.Assign)
            and [getattr(target, "id", None) for target in node.targets] == ["__version__"]
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ]
        self.assertEqual(fallbacks, [declared])
        self.assertEqual(importlib.metadata.version("ac-control"), declared)
        self.assertEqual(ac_control.__version__, declared)

    def test_code_and_unit_files_name_the_pi_zero_2_w(self) -> None:
        """Docstrings, the dashboard, the agent's help and the unit files name the controller's Pi Zero 2 W."""
        root: Path = Path(__file__).resolve().parents[1]
        package: Path = root / "src" / "ac_control"
        sources: list[Path] = [
            *(path for suffix in ("*.py", "*.html", "*.js") for path in sorted(package.rglob(suffix))),
            root / "enclosure" / "__init__.py",
            *sorted((root / "deploy" / "systemd").glob("*.service")),
        ]
        for path in sources:
            text: str = path.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"\b(?:RPi|Raspberry Pi) Zero W\b", str(path.relative_to(root)))
        dashboard: str = (package / "ac_manager" / "templates" / "ac_manager" / "dashboard.html").read_text("utf-8")
        self.assertIn("Raspberry Pi Zero 2 W Nodes", dashboard)
        server: str = (package / "rpi_agent" / "server.py").read_text(encoding="utf-8")
        self.assertIn('argparse.ArgumentParser(description="Mitsubishi CN105 Raspberry Pi Zero 2 W Agent")', server)
        agent_unit: str = (root / "deploy" / "systemd" / "ac-rpi-agent.service").read_text(encoding="utf-8")
        self.assertIn("Description=Mitsubishi CN105 Raspberry Pi Zero 2 W Agent", agent_unit)

    def test_resolve_home_dir_prefers_cwd_with_units_yaml(self) -> None:
        """A working directory with units.yaml is used as the home."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            home_dir = Path(tmp_dir)
            (home_dir / "units.yaml").write_text("units: []\n", encoding="utf-8")
            with (
                patch.dict(os.environ, {"AC_CONTROL_HOME": ""}, clear=False),
                patch("pathlib.Path.cwd", return_value=home_dir),
            ):
                self.assertEqual(_resolve_home_dir(), home_dir.resolve())

    def test_webui_uses_explicit_home_env_from_another_checkout(self) -> None:
        """Use the selected home's database and Gunicorn settings when launched elsewhere."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            caller: Path = Path(tmp_dir)
            selected_home: Path = caller / "selected"
            selected_home.mkdir()
            # A home is recognised by its units.yaml; ac-control-webui refuses to start without one.
            (selected_home / "units.yaml").write_text("units: []\n", encoding="utf-8")
            (caller / ".env").write_text("SQLITE_DB_PATH=wrong.sqlite3\nWEBUI_BIND=localhost:8888\n")
            (selected_home / ".env").write_text(
                "SQLITE_DB_PATH=data/state.sqlite3\nWEBUI_BIND=localhost:8123\nWEBUI_TIMEOUT=45\n"
            )
            result = subprocess.run(  # nosec B603
                [
                    sys.executable,
                    "-c",
                    "import json, sys\n"
                    "from unittest.mock import patch\n"
                    "from ac_control.cli import webui_main\n"
                    "with patch('os.execv') as launch:\n"
                    "    webui_main(['--home-dir', sys.argv[1]])\n"
                    "print(json.dumps(launch.call_args.args[1]))",
                    str(selected_home),
                ],
                cwd=caller,
                env={"PATH": os.defpath, "PYTHONPATH": str(Path(ac_control.__file__).resolve().parents[1])},
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertTrue((selected_home / "data/state.sqlite3").is_file())
            self.assertFalse((caller / "wrong.sqlite3").exists())
            launch_args: list[str] = json.loads(result.stdout.splitlines()[-1])
            self.assertEqual(launch_args[launch_args.index("--bind") + 1], "localhost:8123")
            self.assertEqual(launch_args[launch_args.index("--timeout") + 1], "45")
            # The single worker SQLite needs, and no runtime control socket. The threads only wait for clients: the
            # application handles one request at a time (tests/test_webui_wsgi.py).
            self.assertEqual(launch_args[launch_args.index("--workers") + 1], "1")
            self.assertEqual(launch_args[launch_args.index("--threads") + 1], "8")
            self.assertEqual(launch_args[launch_args.index("--worker-class") + 1], "gthread")
            self.assertIn("--no-control-socket", launch_args)

    def test_explicit_home_env_beats_cwd_with_units_yaml(self) -> None:
        """`AC_CONTROL_HOME` wins over a working directory that also looks like a home."""
        with tempfile.TemporaryDirectory() as cwd_tmp, tempfile.TemporaryDirectory() as env_tmp:
            cwd_home = Path(cwd_tmp)
            (cwd_home / "units.yaml").write_text("units: []\n", encoding="utf-8")
            with (
                patch.dict(os.environ, {"AC_CONTROL_HOME": env_tmp}, clear=False),
                patch("pathlib.Path.cwd", return_value=cwd_home),
            ):
                self.assertEqual(_resolve_home_dir(), Path(env_tmp).resolve())

    def test_dotenv_does_not_override_real_environment(self) -> None:
        """The real environment wins over .env values."""
        from ac_control.webui.settings import _load_dotenv_file

        with tempfile.TemporaryDirectory() as tmp_dir:
            env_file = Path(tmp_dir) / ".env"
            env_file.write_text("AC_TEST_DOTENV_KEY=from-file\n", encoding="utf-8")
            with patch.dict(os.environ, {"AC_TEST_DOTENV_KEY": "real"}, clear=False):
                _load_dotenv_file(env_file)
                self.assertEqual(os.environ["AC_TEST_DOTENV_KEY"], "real")


@override_settings(AC_CONTROL_HOME=Path(__file__).resolve().parents[1] / "examples" / "ac-control-home")
class WebUIAndConfigSyncTests(TestCase):
    """Verify `AC_CONTROL_HOME` YAML synchronization and Django WebUI control views."""

    def setUp(self) -> None:
        """Run dashboard commands against the example rooms' local simulators."""
        self.enterContext(patch.dict(os.environ, {"AC_FALLBACK_SIMULATOR": "1"}))
        self.enterContext(patch("ac_control.ac_manager.client._http_json", side_effect=ConnectionRefusedError))
        # Each test starts from fresh simulators instead of the previous test's AC state.
        self.enterContext(patch.dict("ac_control.ac_manager.client._LOCAL_SIMULATORS", clear=True))
        self.client = Client()

    def test_sync_from_home_config(self) -> None:
        """The example home syncs its units and schedules."""
        counts = sync_from_home_config()
        self.assertGreaterEqual(counts["units"], 2)
        self.assertGreaterEqual(counts["schedules"], 2)
        self.assertTrue(ACUnit.objects.filter(slug="living-room").exists())
        self.assertTrue(ACSchedule.objects.exists())

    def test_dashboard_and_control_endpoints(self) -> None:
        """Dashboard, static files and control endpoints work against simulators."""
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Mitsubishi CN105")
        # The log no longer has GPIO entries: the switch that wrote them is gone.
        self.assertContains(resp, "<h2>Recent Command &amp; OTA Log</h2>", html=True)

        # WhiteNoise serves static assets even when Gunicorn runs with DJANGO_DEBUG=false
        static_resp = self.client.get("/static/ac_manager/app.js")
        self.assertEqual(static_resp.status_code, 200)

        ov = self.client.get("/api/overview").json()
        self.assertGreaterEqual(len(ov["units"]), 2)
        slug = ov["units"][0]["slug"]

        upd = self.client.post(
            f"/api/units/{slug}/update",
            data=json.dumps({"power": "ON", "mode": "HEAT", "target_temp": 24.5}),
            content_type="application/json",
        ).json()
        self.assertTrue(upd["ok"])
        self.assertEqual(upd["unit"]["power"], "ON")
        self.assertEqual(upd["unit"]["mode"], "HEAT")
        self.assertEqual(upd["unit"]["target_temp"], 24.5)
        self.assertTrue(upd["unit"]["led_state"])

        toggled = self.client.post(f"/api/units/{slug}/toggle").json()
        self.assertEqual(toggled["unit"]["power"], "OFF")
        self.assertFalse(toggled["unit"]["led_state"])

        ota_single = self.client.post(f"/api/units/{slug}/ota-update").json()
        self.assertTrue(ota_single["ok"])
        self.assertEqual(ota_single["ota"]["new_version"], compute_agent_version())

        ota_all = self.client.post("/api/ota-update-all").json()
        self.assertTrue(ota_all["ok"])
        self.assertGreaterEqual(len(ota_all["results"]), 2)
        self.assertGreaterEqual(CommandLog.objects.count(), 4)

    def test_http_error_reports_failure_without_simulator_fallback(self) -> None:
        """An agent's HTTP 400 is reported without a simulator fallback."""
        sync_from_home_config()
        unit = ACUnit.objects.get(slug="living-room")
        http_400 = HTTPError(
            f"http://{unit.host}:{unit.port}/api/state",
            400,
            "Bad Request",
            Message(),
            None,
        )
        # A valid value the agent still rejects: the WebUI now refuses invalid values itself.
        with patch("ac_control.ac_manager.client._http_json", side_effect=http_400):
            resp = self.client.post(
                f"/api/units/{unit.slug}/update",
                data=json.dumps({"mode": "HEAT"}),
                content_type="application/json",
            )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["unit"]["is_online"])
        self.assertIn("400", payload["unit"]["last_error"])

        with self.assertRaises(CommandError):
            call_command("push_ota", unit="nonexistent-room")
