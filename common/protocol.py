"""Cyber Heist wire protocol v1 (see PROTOCOL.md).

Frame on the TCP stream:  [4-byte big-endian length][UTF-8 JSON payload]
Payload (envelope):       {"type": str, "seq": int, "ts": float, "data": dict}
"""
from __future__ import annotations

import json
import struct
import time
from typing import Any, Protocol

from common import config

HEADER = struct.Struct("!I")  # "!" = network byte order (big-endian), "I" = unsigned 32-bit
REQUIRED_FIELDS = ("type", "seq", "ts", "data")

CLIENT_TYPES = frozenset({"HELLO", "INPUT", "PING", "CHAT", "READY", "TEAM_SELECT", "MAP_VOTE", "BYE"})
SERVER_TYPES = frozenset({"WELCOME", "REJECT", "ERROR", "STATE", "SCOREBOARD", "EVENT", "LOBBY", "MATCH_START",
                          "MATCH_END", "PONG", "CHAT", "BYE"})
MESSAGE_TYPES = CLIENT_TYPES | SERVER_TYPES


class ProtocolError(Exception):
    """The peer broke PROTOCOL.md (bad length, bad JSON, missing fields, repeated seq).

    The only safe reaction is to close the connection: the byte stream can no
    longer be trusted to be aligned on frame boundaries. `code` is the short
    reason sent to the peer in an ERROR message before closing.
    """

    def __init__(self, message: str, code: str = "bad_frame") -> None:
        super().__init__(message)
        self.code = code


class Receivable(Protocol):
    """Anything with a socket-like recv() (a real socket, or a test double)."""

    def recv(self, bufsize: int) -> bytes: ...


class Sendable(Protocol):
    """Anything with a socket-like sendall()."""

    def sendall(self, data: bytes) -> None: ...


def encode_message(msg_type: str, seq: int, data: dict[str, Any], ts: float | None = None) -> bytes:
    """Build one complete frame (length prefix + JSON) ready for sendall()."""
    envelope = {"type": msg_type, "seq": seq, "ts": time.time() if ts is None else ts, "data": data}
    payload = json.dumps(envelope, separators=(",", ":")).encode(config.TEXT_ENCODING)
    if len(payload) > config.MAX_PAYLOAD_BYTES:
        raise ProtocolError(f"outgoing {msg_type} is {len(payload)} bytes (max {config.MAX_PAYLOAD_BYTES})",
                            "frame_too_large")
    return HEADER.pack(len(payload)) + payload


def validate_envelope(envelope: Any) -> dict[str, Any]:
    """Check that a decoded JSON value is a well-formed envelope; return it."""
    if not isinstance(envelope, dict):
        raise ProtocolError("payload is not a JSON object", "bad_envelope")
    missing = [field for field in REQUIRED_FIELDS if field not in envelope]
    if missing:
        raise ProtocolError(f"missing fields: {', '.join(missing)}", "bad_envelope")
    if not isinstance(envelope["type"], str) or envelope["type"] not in MESSAGE_TYPES:
        raise ProtocolError(f"unknown message type: {envelope['type']!r}", "bad_envelope")
    seq = envelope["seq"]
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise ProtocolError(f"seq must be a non-negative integer, got {seq!r}", "bad_envelope")
    ts = envelope["ts"]
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        raise ProtocolError(f"ts must be a number, got {ts!r}", "bad_envelope")
    if not isinstance(envelope["data"], dict):
        raise ProtocolError("data must be a JSON object", "bad_envelope")
    return envelope


def decode_payload(payload: bytes) -> dict[str, Any]:
    """Turn payload bytes (without the length prefix) into a validated envelope."""
    try:
        envelope = json.loads(payload.decode(config.TEXT_ENCODING))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(f"bad JSON: {exc}", "bad_json") from exc
    return validate_envelope(envelope)


def recv_exact(sock: Receivable, n: int) -> bytes:
    """Read exactly n bytes.

    TCP is a byte stream, not a message stream: one recv() can return only part
    of a frame, or the end of one frame plus the start of the next. So we keep
    calling recv() until we have exactly n bytes, never more.
    """
    buffer = bytearray()
    while len(buffer) < n:
        chunk = sock.recv(n - len(buffer))
        if not chunk:  # b"" means the peer closed the connection
            raise ConnectionError("peer closed the connection")
        buffer += chunk
    return bytes(buffer)


def read_frame(sock: Receivable) -> bytes:
    """Read one frame from the stream and return its payload bytes."""
    (length,) = HEADER.unpack(recv_exact(sock, HEADER.size))
    if length == 0:
        raise ProtocolError("zero-length frame")
    if length > config.MAX_PAYLOAD_BYTES:
        raise ProtocolError(f"frame of {length} bytes exceeds max {config.MAX_PAYLOAD_BYTES}", "frame_too_large")
    return recv_exact(sock, length)


class MessageReader:
    """Reads whole messages from one connection and enforces strictly increasing seq."""

    def __init__(self, sock: Receivable) -> None:
        self.sock = sock
        self.last_seq = -1
        self.messages = 0       # counters for the F3 network HUD / STATS
        self.bytes = 0

    def read(self) -> dict[str, Any]:
        """Block until one full, valid message arrives; return its envelope."""
        payload = read_frame(self.sock)
        self.messages += 1
        self.bytes += HEADER.size + len(payload)
        envelope = decode_payload(payload)
        if envelope["seq"] <= self.last_seq:
            raise ProtocolError(f"seq {envelope['seq']} is not greater than previous {self.last_seq}", "bad_seq")
        self.last_seq = envelope["seq"]
        return envelope


class MessageSender:
    """Numbers and sends messages on one connection.

    Must be used by one thread at a time (the server's per-client writer thread,
    or the client's writer thread), which keeps seq strictly increasing on the wire.
    """

    def __init__(self, sock: Sendable) -> None:
        self.sock = sock
        self.next_seq = 0
        self.messages = 0
        self.bytes = 0

    def send(self, msg_type: str, data: dict[str, Any]) -> None:
        """Encode and send one message; raises OSError if the socket fails."""
        frame = encode_message(msg_type, self.next_seq, data)
        self.next_seq += 1
        self.sock.sendall(frame)
        self.messages += 1
        self.bytes += len(frame)
