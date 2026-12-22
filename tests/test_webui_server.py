"""Tests that start the real `ac-control-webui` on a loopback port."""

from __future__ import annotations

import contextlib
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


# What clients that hold up nobody else have sent so far: nothing (a browser's spare connection), a request cut off in
# its headers, one whose body never comes, and one with a form too long to accept, in which Django looks for its token.
STALLED_REQUESTS: tuple[bytes, ...] = (
    b"",
    b"",
    b"",
    b"GET /api/overview HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Cut",
    b"POST /api/units/den/update HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 15\r\n\r\n",
    b"POST /api/units/den/update HTTP/1.1\r\nHost: 127.0.0.1\r\nCookie: csrftoken=" + b"a" * 32 + b"\r\n"
    b"Content-Type: multipart/form-data; boundary=x\r\nContent-Length: 3000000\r\n\r\n",
)


@pytest.mark.parametrize("options", [[], ["--dev"]], ids=["gunicorn", "dev"])
def test_clients_that_stop_sending_do_not_hold_up_other_requests(options: list[str], tmp_path: Path) -> None:
    """The overview still arrives while other clients keep their connections open without finishing a request.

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
        give_up: float = time.monotonic() + 60.0
        while True:
            try:
                assert [unit["slug"] for unit in get_overview(port, 5.0)["units"]] == ["den"]
                break
            except OSError:
                assert server.poll() is None and time.monotonic() < give_up, log.read_text(encoding="utf-8")
                time.sleep(0.2)
        with contextlib.ExitStack() as stalled:
            for sent in STALLED_REQUESTS:
                client: socket.socket = stalled.enter_context(socket.create_connection(("127.0.0.1", port), 5.0))
                client.sendall(sent)
            # Let the server take these connections first.
            time.sleep(0.5)
            # A single waiting thread would need 5 s for each silent connection and never get past the cut-off request.
            assert [unit["slug"] for unit in get_overview(port, 10.0)["units"]] == ["den"]
    finally:
        server.terminate()
        try:
            server.wait(timeout=20.0)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5.0)
