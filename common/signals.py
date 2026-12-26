"""Make SIGTERM and Windows Ctrl+Break behave like Ctrl+C (KeyboardInterrupt).

Then every program (server, client, bots) has one clean-shutdown path:
catch KeyboardInterrupt, send BYE, close sockets.
"""
from __future__ import annotations

import signal
from typing import Any


def _raise_keyboard_interrupt(signum: int, frame: Any) -> None:
    raise KeyboardInterrupt


def install_interrupt_handlers() -> None:
    """Call once from the main thread at program start."""
    signal.signal(signal.SIGTERM, _raise_keyboard_interrupt)
    if hasattr(signal, "SIGBREAK"):  # Windows only
        signal.signal(signal.SIGBREAK, _raise_keyboard_interrupt)
