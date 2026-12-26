"""LAN discovery over UDP: message format and network helpers shared by server and client.

DISCOVER (client broadcast) and OFFER (server reply) are single JSON datagrams; see PROTOCOL.md.
Only the standard library: socket + json.
"""
from __future__ import annotations

import json
import secrets
import socket
from typing import Any

from common import config

DISCOVER = "DISCOVER"
OFFER = "OFFER"
NONCE_HEX_DIGITS = 16
LIMITED_BROADCAST = "255.255.255.255"   # "everyone on this network segment"


def new_nonce() -> str:
    return secrets.token_hex(NONCE_HEX_DIGITS // 2)


def encode(message: dict[str, Any]) -> bytes:
    """One datagram. Raises ValueError if it would be too big."""
    data = json.dumps(message, separators=(",", ":")).encode(config.TEXT_ENCODING)
    if len(data) > config.DISCOVERY_MAX_BYTES:
        raise ValueError(f"discovery datagram too big ({len(data)} bytes)")
    return data


def decode(data: bytes, expected_type: str) -> dict[str, Any] | None:
    """Parse a datagram; None if it is too big, not JSON, the wrong type or has a bad nonce."""
    if len(data) > config.DISCOVERY_MAX_BYTES:
        return None
    try:
        message = json.loads(data.decode(config.TEXT_ENCODING))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(message, dict) or message.get("type") != expected_type:
        return None
    nonce = message.get("nonce")
    if not isinstance(nonce, str) or len(nonce) != NONCE_HEX_DIGITS:
        return None
    if type(message.get("version")) is not int:
        return None
    if expected_type == OFFER:
        if type(message.get("tcp_port")) is not int or not 0 < message["tcp_port"] < 65536:
            return None
        if not isinstance(message.get("name"), str):
            return None
    return message


def make_discover(nonce: str) -> dict[str, Any]:
    return {"type": DISCOVER, "version": config.PROTOCOL_VERSION, "nonce": nonce}


def make_offer(nonce: str, name: str, tcp_port: int, players: int, max_players: int, phase: str,
               map_name: str = config.MAP_NAME) -> dict[str, Any]:
    return {"type": OFFER, "version": config.PROTOCOL_VERSION, "nonce": nonce,
            "name": name[:config.SERVER_NAME_MAX_LEN], "tcp_port": tcp_port, "players": players,
            "max_players": max_players, "phase": phase, "map": map_name}


def get_lan_ips() -> list[str]:
    """Best-effort list of this machine's IPv4 LAN addresses, most likely one first.

    The first entry is the interface the OS routes LAN traffic through (usually
    Wi-Fi). Others may be virtual adapters (VPN, WSL, Hyper-V).
    """
    primary: list[str] = []
    try:
        # connect() on UDP sends nothing; it only makes the OS choose the outgoing interface.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(config.LAN_PROBE_ADDRESS)
            primary.append(probe.getsockname()[0])
    except OSError:
        pass
    others: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            others.add(info[4][0])
    except socket.gaierror:
        pass
    ips = primary + sorted(others - set(primary))
    return [ip for ip in ips if not ip.startswith("127.")]


def broadcast_addresses(ips: list[str]) -> list[str]:
    """Where to send DISCOVER: the limited broadcast plus x.y.z.255 for each LAN address.

    Windows sends 255.255.255.255 out of only one adapter; the directed broadcasts reach the
    others too. The stdlib can't read netmasks portably, so we assume /24 (almost every home
    router and phone hotspot); with another mask the limited broadcast still works.
    """
    directed = [ip.rsplit(".", 1)[0] + ".255" for ip in ips]
    return [LIMITED_BROADCAST] + sorted(set(directed))
