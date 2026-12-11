"""Module entry point allowing `python3 -m rpi_agent` or `python3 -m ac_control.rpi_agent`."""

from __future__ import annotations

from .server import main

if __name__ == "__main__":
    main()
