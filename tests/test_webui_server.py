"""Tests that start the real `ac-control-webui` on a loopback port."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

import pytest

import ac_control

UNITS_YAML: str = """
units:
  - slug: "den"
    name: "Den"
    host: "127.0.0.1"
    port: 9
"""


def free_port() -> int:
    """Return a loopback port that nothing listens on.

    Returns:
        The port.

    """
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def get_overview(port: int, timeout: float) -> Any:
    """Fetch `/api/overview` without a proxy.

    Args:
        port: The WebUI's port.
        timeout: Socket timeout in seconds.

    Returns:
        The decoded reply.

    """
    opener: urllib.request.OpenerDirector = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}/api/overview", timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


@pytest.mark.parametrize("options", [[], ["--dev"]], ids=["gunicorn", "dev"])
def test_a_connection_that_sends_nothing_does_not_hold_up_other_requests(options: list[str], tmp_path: Path) -> None:
    """A browser's spare connection stays silent; the overview still arrives long before the old 30 s.

    Args:
        options: Extra `ac-control-webui` options.
        tmp_path: Per-test temporary directory, used as the home.

    """
    (tmp_path / "units.yaml").write_text(UNITS_YAML, encoding="utf-8")
    port: int = free_port()
    log: Path = tmp_path / "webui.log"
    with log.open("wb") as output:
        server: subprocess.Popen[bytes] = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "from ac_control.cli import webui_main; webui_main()",
                "--home-dir",
                str(tmp_path),
                "--bind",
                f"127.0.0.1:{port}",
                *options,
            ],
            cwd=tmp_path,
            env={"PATH": os.defpath, "PYTHONPATH": str(Path(ac_control.__file__).resolve().parents[1])},
            stdout=output,
            stderr=output,
        )
    try:
        give_up: float = time.monotonic() + 80.0
        while True:
            try:
                assert [unit["slug"] for unit in get_overview(port, 5.0)["units"]] == ["den"]
                break
            except OSError:
                assert server.poll() is None and time.monotonic() < give_up, log.read_text(encoding="utf-8")
                time.sleep(0.2)
        with socket.create_connection(("127.0.0.1", port), timeout=5.0):
            # Let the server take the silent connection first.
            time.sleep(0.5)
            started: float = time.monotonic()
            assert [unit["slug"] for unit in get_overview(port, 20.0)["units"]] == ["den"]
            assert time.monotonic() - started < 15.0
    finally:
        server.terminate()
        try:
            server.wait(timeout=20.0)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5.0)
