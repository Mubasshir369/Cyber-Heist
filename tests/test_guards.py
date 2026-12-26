"""M3 reliability guards: rate limiter, flood kick, protocol errors (ERROR with a code)."""
from __future__ import annotations

import socket
import struct
import time

from common import config
from common.protocol import HEADER, MessageReader, encode_message
from common.ratelimit import LogThrottle, RateLimiter
from server.server import GameServer
from tests.conftest import lan_host, raw_hello, raw_hello_with_sender, wait_for


# ---- RateLimiter / LogThrottle (fake clock) ---------------------------------------------
def limiter(limit: int = 3, window: float = 1.0, sustain: float = 3.0) -> RateLimiter:
    return RateLimiter(limit, window, sustain, log_interval=2.0)


def test_limiter_allows_up_to_limit_then_denies() -> None:
    rl = limiter()
    assert [rl.allow(0.0), rl.allow(0.1), rl.allow(0.2), rl.allow(0.3)] == [True, True, True, False]
    assert rl.denied_total == 1


def test_limiter_window_slides() -> None:
    rl = limiter()
    for t in (0.0, 0.1, 0.2):
        assert rl.allow(t)
    assert not rl.allow(0.9)
    assert rl.allow(1.0)          # the event at 0.0 has left the window
    assert not rl.allow(1.05)     # 0.1, 0.2 and 1.0 are still inside


def test_flood_needs_sustained_denials() -> None:
    rl = limiter(limit=10, sustain=3.0)
    t = 0.0
    while t < 2.9:                 # 100 messages/s against a limit of 10/s
        rl.allow(t)
        t += 0.01
    assert not rl.flooding(t)
    while t < 3.1:
        rl.allow(t)
        t += 0.01
    assert rl.flooding(t)


def test_flood_resets_after_a_quiet_window() -> None:
    rl = limiter(limit=10, sustain=3.0)
    t = 0.0
    while t < 2.0:
        rl.allow(t)
        t += 0.01
    t += 1.5                       # pause: the client behaves for more than a window
    for _ in range(5):
        rl.allow(t)
        t += 0.1
    assert rl.flood_start is None
    assert not rl.flooding(t)


def test_log_throttle_reports_first_then_summarises() -> None:
    lt = LogThrottle(2.0)
    assert lt.hit(0.0) == 1        # first problem: log at once
    assert [lt.hit(0.5), lt.hit(1.0), lt.hit(1.5)] == [0, 0, 0]
    assert lt.hit(2.0) == 4        # summary: 3 quiet ones + this one


# ---- integration: guards on a real server ------------------------------------------------
def read_until(sock: socket.socket, msg_type: str, timeout: float = 6.0) -> dict | None:
    """Read messages until one of msg_type arrives (None if the socket closes first)."""
    sock.settimeout(timeout)
    reader = MessageReader(sock)
    try:
        while True:
            message = reader.read()
            if message["type"] == msg_type:
                return message
    except (OSError, ConnectionError):
        return None


def test_input_rate_limit_discards_extra_inputs_but_keeps_client(server: GameServer) -> None:
    sock, sender, welcome = raw_hello_with_sender(server.port, {"name": "Spammer"})
    pid = welcome["data"]["player_id"]
    try:
        for i in range(1, 81):     # 80 INPUTs at once: over the 60/s INPUT limit, under 100 msgs/s
            sender.send("INPUT", {"seq_in": i, "dx": 0, "dy": 0, "aim_angle": 0, "fire": False, "interact": False})
        assert wait_for(lambda: server.clients[pid].input_limit.denied_total >= 20)
        sender.send("PING", {"t": time.time()})
        assert read_until(sock, "PONG") is not None   # still connected
    finally:
        sock.close()


def test_garbage_input_is_ignored_not_fatal(server: GameServer) -> None:
    sock, sender, welcome = raw_hello_with_sender(server.port, {"name": "Garbage"})
    try:
        sender.send("INPUT", {"seq_in": "x", "dx": "fast", "dy": None})
        sender.send("INPUT", {"seq_in": 1, "dx": 1e9, "dy": -1e9, "aim_angle": 0, "fire": False, "interact": False})
        sender.send("PING", {"t": time.time()})
        assert read_until(sock, "PONG") is not None
        player = server.game.players[welcome["data"]["player_id"]]
        assert abs(player.dx) <= 1.0 and abs(player.dy) <= 1.0
    finally:
        sock.close()


def test_sustained_flood_gets_error_and_kick_without_hold(server: GameServer) -> None:
    sock, sender, welcome = raw_hello_with_sender(server.port, {"name": "Flooder"})
    pid, token = welcome["data"]["player_id"], welcome["data"]["token"]
    end = time.monotonic() + config.FLOOD_DISCONNECT_SECONDS + 1.0
    try:
        while time.monotonic() < end:  # ~400 PING/s
            sender.send("PING", {"t": time.time()})
            time.sleep(0.0025)
    except OSError:
        pass                           # the server already closed us
    error = read_until(sock, "ERROR")
    sock.close()
    # ERROR is best effort here: the server closes while our flood is still unread in its
    # buffer, so TCP may reset the connection and throw the ERROR away before we read it.
    assert error is None or error["data"]["code"] == "flood"
    assert wait_for(lambda: pid not in server.game.players)   # removed at once, no 30 s hold
    assert server.totals["errors_sent"] >= 1
    assert token not in server.sessions and server.totals["flood_kicks"] == 1


def test_oversized_frame_gets_error_frame_too_large(server: GameServer) -> None:
    sock, _ = raw_hello(server.port, {"name": "Big"})
    sock.sendall(HEADER.pack(config.MAX_PAYLOAD_BYTES + 1))   # header only: rejected before reading the body
    error = read_until(sock, "ERROR")
    sock.close()
    assert error is not None and error["data"]["code"] == "frame_too_large"


def test_oversized_frame_before_hello_is_rejected_too(server: GameServer) -> None:
    sock = socket.create_connection((lan_host(), server.port), timeout=5.0)
    sock.sendall(struct.pack("!I", 10 * config.MAX_PAYLOAD_BYTES))
    error = read_until(sock, "ERROR")
    sock.close()
    assert error is not None and error["data"]["code"] == "frame_too_large"


def test_repeated_seq_gets_error_bad_seq(server: GameServer) -> None:
    sock, _ = raw_hello(server.port, {"name": "Replayer"})
    sock.sendall(encode_message("PING", 0, {"t": 1.0}))       # seq 0 was used by HELLO
    error = read_until(sock, "ERROR")
    sock.close()
    assert error is not None and error["data"]["code"] == "bad_seq"


def test_bad_json_gets_error_bad_json(server: GameServer) -> None:
    sock, _ = raw_hello(server.port, {"name": "Broken"})
    payload = b"{not json"
    sock.sendall(HEADER.pack(len(payload)) + payload)
    error = read_until(sock, "ERROR")
    sock.close()
    assert error is not None and error["data"]["code"] == "bad_json"


def test_protocol_error_removes_the_player_without_hold(server: GameServer) -> None:
    """A protocol error is a broken client, not a network drop: no reconnect slot."""
    sock, welcome = raw_hello(server.port, {"name": "Oops"})
    sock.sendall(HEADER.pack(0))
    error = read_until(sock, "ERROR")
    sock.close()
    assert error is not None and error["data"]["code"] == "bad_frame"
    assert wait_for(lambda: welcome["data"]["player_id"] not in server.game.players)
