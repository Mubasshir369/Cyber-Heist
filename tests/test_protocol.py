"""Protocol tests: framing over real connected sockets (socket.socketpair)."""
from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Iterator

import pytest

from common import config
from common.protocol import (HEADER, MessageReader, MessageSender, ProtocolError,
                             encode_message, read_frame, recv_exact)


class CountingSocket:
    """Wraps a socket and counts recv() calls, to prove a frame arrived in pieces."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.calls = 0

    def recv(self, n: int) -> bytes:
        self.calls += 1
        return self.sock.recv(n)


@pytest.fixture
def pair() -> Iterator[tuple[socket.socket, socket.socket]]:
    a, b = socket.socketpair()
    a.settimeout(5)
    b.settimeout(5)
    yield a, b
    a.close()
    b.close()


def raw_frame(payload: bytes) -> bytes:
    return HEADER.pack(len(payload)) + payload


def envelope_bytes(**fields: object) -> bytes:
    return json.dumps(fields).encode("utf-8")


def test_round_trip(pair: tuple[socket.socket, socket.socket]) -> None:
    a, b = pair
    MessageSender(a).send("PING", {"t": 123.5, "rtt_ms": None})
    msg = MessageReader(b).read()
    assert msg["type"] == "PING"
    assert msg["seq"] == 0
    assert msg["data"] == {"t": 123.5, "rtt_ms": None}
    assert isinstance(msg["ts"], float)


def test_sender_numbers_messages(pair: tuple[socket.socket, socket.socket]) -> None:
    a, b = pair
    sender, reader = MessageSender(a), MessageReader(b)
    for _ in range(3):
        sender.send("INPUT", {"dx": 1, "dy": 0})
    assert [reader.read()["seq"] for _ in range(3)] == [0, 1, 2]


def test_frame_split_across_many_recv_calls(pair: tuple[socket.socket, socket.socket]) -> None:
    a, b = pair
    frame = encode_message("STATE", 7, {"players": [{"id": i, "x": i * 10.0} for i in range(20)]})

    def trickle() -> None:  # send 3 bytes at a time with pauses, like a slow network
        for i in range(0, len(frame), 3):
            a.sendall(frame[i:i + 3])
            time.sleep(0.001)

    sender = threading.Thread(target=trickle)
    sender.start()
    counting = CountingSocket(b)
    msg = MessageReader(counting).read()
    sender.join()
    assert msg["seq"] == 7
    assert len(msg["data"]["players"]) == 20
    assert counting.calls > 2  # the frame really arrived in several pieces


def test_two_frames_in_one_recv(pair: tuple[socket.socket, socket.socket]) -> None:
    a, b = pair
    a.sendall(encode_message("PING", 1, {"t": 1}) + encode_message("PING", 2, {"t": 2}))
    reader = MessageReader(b)
    assert reader.read()["data"]["t"] == 1
    assert reader.read()["data"]["t"] == 2


def test_oversize_length_rejected(pair: tuple[socket.socket, socket.socket]) -> None:
    a, b = pair
    a.sendall(HEADER.pack(config.MAX_PAYLOAD_BYTES + 1))
    with pytest.raises(ProtocolError, match="exceeds"):
        read_frame(b)


def test_oversize_outgoing_rejected() -> None:
    with pytest.raises(ProtocolError):
        encode_message("CHAT", 0, {"text": "x" * config.MAX_PAYLOAD_BYTES})


def test_zero_length_rejected(pair: tuple[socket.socket, socket.socket]) -> None:
    a, b = pair
    a.sendall(HEADER.pack(0))
    with pytest.raises(ProtocolError, match="zero"):
        read_frame(b)


def test_bad_json_rejected(pair: tuple[socket.socket, socket.socket]) -> None:
    a, b = pair
    a.sendall(raw_frame(b"{not json"))
    with pytest.raises(ProtocolError, match="bad JSON"):
        MessageReader(b).read()


def test_bad_utf8_rejected(pair: tuple[socket.socket, socket.socket]) -> None:
    a, b = pair
    a.sendall(raw_frame(b"\xff\xfe\xfd"))
    with pytest.raises(ProtocolError):
        MessageReader(b).read()


@pytest.mark.parametrize("missing", ["type", "seq", "ts", "data"])
def test_missing_field_rejected(pair: tuple[socket.socket, socket.socket], missing: str) -> None:
    a, b = pair
    fields = {"type": "PING", "seq": 0, "ts": 1.0, "data": {}}
    del fields[missing]
    a.sendall(raw_frame(envelope_bytes(**fields)))
    with pytest.raises(ProtocolError, match="missing"):
        MessageReader(b).read()


@pytest.mark.parametrize("fields", [
    {"type": "NOPE", "seq": 0, "ts": 1.0, "data": {}},        # unknown type
    {"type": "PING", "seq": "1", "ts": 1.0, "data": {}},      # seq not an int
    {"type": "PING", "seq": 0, "ts": "now", "data": {}},      # ts not a number
    {"type": "PING", "seq": 0, "ts": 1.0, "data": [1, 2]},    # data not an object
])
def test_wrong_field_types_rejected(pair: tuple[socket.socket, socket.socket], fields: dict) -> None:
    a, b = pair
    a.sendall(raw_frame(envelope_bytes(**fields)))
    with pytest.raises(ProtocolError):
        MessageReader(b).read()


def test_repeated_seq_rejected(pair: tuple[socket.socket, socket.socket]) -> None:
    a, b = pair
    a.sendall(encode_message("PING", 5, {"t": 1}) + encode_message("PING", 5, {"t": 2}))
    reader = MessageReader(b)
    reader.read()
    with pytest.raises(ProtocolError, match="not greater"):
        reader.read()


def test_decreasing_seq_rejected(pair: tuple[socket.socket, socket.socket]) -> None:
    a, b = pair
    a.sendall(encode_message("PING", 5, {"t": 1}) + encode_message("PING", 4, {"t": 2}))
    reader = MessageReader(b)
    reader.read()
    with pytest.raises(ProtocolError):
        reader.read()


def test_peer_close_mid_frame_raises_connection_error(pair: tuple[socket.socket, socket.socket]) -> None:
    a, b = pair
    frame = encode_message("PING", 0, {"t": 1})
    a.sendall(frame[:5])
    a.close()
    with pytest.raises(ConnectionError):
        read_frame(b)


def test_recv_exact_never_reads_past_n(pair: tuple[socket.socket, socket.socket]) -> None:
    a, b = pair
    a.sendall(b"abcdef")
    assert recv_exact(b, 4) == b"abcd"
    assert recv_exact(b, 2) == b"ef"
