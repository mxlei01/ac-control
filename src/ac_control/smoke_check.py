"""Post-deploy stdlib smoke check for the Mitsubishi AC Control WebUI."""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from typing import Any, Dict

# The WebUI is on this host or the home network: ignore `http_proxy` and the like.
_OPENER: urllib.request.OpenerDirector = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def wait_and_run_smoke_check(base_url: str, attempts: int = 15, delay_seconds: float = 2.0) -> None:
    """Retry the smoke check while Gunicorn finishes booting after a `systemctl restart`.

    Args:
        base_url: Root URL of the deployed WebUI (e.g. `http://127.0.0.1:8000`).
        attempts: Maximum number of attempts before giving up.
        delay_seconds: Seconds to sleep between failed attempts.

    Raises:
        RuntimeError: If the WebUI never passes the smoke check.

    """
    last_error: Exception | None = None
    for _ in range(attempts):
        try:
            run_smoke_check(base_url)
            return
        except Exception as exc:
            last_error = exc
            time.sleep(delay_seconds)
    raise RuntimeError(f"WebUI not healthy after {attempts} attempts: {last_error}")


def run_smoke_check(base_url: str) -> None:
    """Verify the dashboard HTML, static assets, and `/api/overview` JSON endpoint respond cleanly.

    Args:
        base_url: Root URL of the deployed WebUI (e.g. `http://ac-vm.lan:8000`).

    Raises:
        RuntimeError: If any endpoint returns a non-200 status or invalid payload.

    """
    root: str = base_url.rstrip("/")
    with _OPENER.open(f"{root}/", timeout=10) as resp:
        html: str = resp.read().decode("utf-8")
        if resp.status != 200 or "Mitsubishi CN105" not in html:
            raise RuntimeError(f"Dashboard check failed: status={resp.status}")

    # WhiteNoise must serve static files because Gunicorn runs with DJANGO_DEBUG=false
    with _OPENER.open(f"{root}/static/ac_manager/app.js", timeout=10) as resp:
        if resp.status != 200:
            raise RuntimeError(f"Static asset check failed: status={resp.status}")

    with _OPENER.open(f"{root}/api/overview", timeout=10) as resp:
        payload: Dict[str, Any] = json.loads(resp.read().decode("utf-8"))
        if resp.status != 200 or "units" not in payload or "meta" not in payload:
            raise RuntimeError(f"Overview API check failed: status={resp.status}")

    print(f"Smoke check passed for {root} ({len(payload['units'])} units configured)")


def main() -> None:
    """Run the WebUI smoke check CLI against `AC_WEBUI_BASE_URL` or localhost."""
    target: str = os.environ.get("AC_WEBUI_BASE_URL", "http://127.0.0.1:8000")
    try:
        wait_and_run_smoke_check(target)
    except Exception as exc:
        print(f"SMOKE CHECK FAILED: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
