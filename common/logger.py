"""Timestamped logging shared by server, client and bots.

Format: ``HH:MM:SS.mmm | SERVER | INFO | message``. The role column is the
logger name, so one process (the bot swarm) can log as BOT1, BOT2, ...
"""
from __future__ import annotations

import logging
import sys

LOG_FORMAT = "%(asctime)s.%(msecs)03d | %(name)s | %(levelname)s | %(message)s"
DATE_FORMAT = "%H:%M:%S"


def setup_logging(log_file: str | None = None, debug: bool = False) -> None:
    """Configure console (and optional file) logging once per process."""
    formatter = logging.Formatter(LOG_FORMAT, DATE_FORMAT)
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file:
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    root = logging.getLogger()
    root.handlers.clear()
    for handler in handlers:
        handler.setFormatter(formatter)
        root.addHandler(handler)
    root.setLevel(logging.DEBUG if debug else logging.INFO)


def get_logger(role: str) -> logging.Logger:
    """Return the logger for a role such as SERVER, CLIENT or BOT3."""
    return logging.getLogger(role.upper())
