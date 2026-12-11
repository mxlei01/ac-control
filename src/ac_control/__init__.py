"""Mitsubishi Electric CN105 AC control via Raspberry Pi Zero 2 W and Django WebUI."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

try:
    __version__: str = version("ac-control")
except PackageNotFoundError:
    __version__ = "0.1.8"

__all__: list[str] = ["__version__"]
