"""Shared fixtures: a real GameServer on a free port, and raw-socket helpers.

The test host is this machine's LAN address (or CYBERHEIST_TEST_HOST), never a
hardcoded loopback address; the server binds 0.0.0.0 as in real use.
"""
from __future__ import annotations

import os
import socket
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from common import config
from common.protocol import MessageReader, MessageSender
from server.server import GameServer


def lan_host() -> str:
    """This machine's LAN address (override with CYBERHEIST_TEST_HOST)."""
    return os.environ.get("CYBERHEIST_TEST_HOST") or socket.gethostbyname(socket.gethostname())



@pytest.fixture
def server() -> Iterator[GameServer]:
    srv = GameServer(config.DEFAULT_BIND_HOST, 0, discovery_port=0)   # any free UDP port too
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    assert srv.ready.wait(5.0)
    yield srv
    srv.stop_event.set()
    thread.join(5.0)


def raw_hello(port: int, data: dict[str, Any]) -> tuple[socket.socket, dict[str, Any]]:
    """Open a raw socket, send HELLO and return (socket, reply)."""
    sock, _, reply = raw_hello_with_sender(port, data)
    return sock, reply


def raw_hello_with_sender(port: int, data: dict[str, Any]) -> tuple[socket.socket, MessageSender, dict[str, Any]]:
    sock = socket.create_connection((lan_host(), port), timeout=5.0)
    sender = MessageSender(sock)
    sender.send("HELLO", {"version": config.PROTOCOL_VERSION, **data})
    return sock, sender, MessageReader(sock).read()


def wait_for(predicate, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


