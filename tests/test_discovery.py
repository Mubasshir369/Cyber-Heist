"""M3 LAN discovery: DISCOVER/OFFER format, the server responder and the client search."""
from __future__ import annotations

import json
import os
import socket
import threading

import pytest

from client.discovery import discover_servers, parse_address
from common import config
from common.discovery import (DISCOVER, OFFER, broadcast_addresses, decode, encode, make_discover, make_offer,
                              new_nonce)
from server.server import GameServer
from tests.conftest import lan_host, raw_hello


# ---- message format ------------------------------------------------------------------------
def test_discover_round_trip() -> None:
    nonce = new_nonce()
    message = decode(encode(make_discover(nonce)), DISCOVER)
    assert message == {"type": DISCOVER, "version": config.PROTOCOL_VERSION, "nonce": nonce}


def test_offer_round_trip_and_name_is_capped() -> None:
    offer = make_offer(new_nonce(), "X" * 100, 5555, 3, 12, "LOBBY")
    parsed = decode(encode(offer), OFFER)
    assert parsed is not None and parsed["tcp_port"] == 5555 and len(parsed["name"]) == config.SERVER_NAME_MAX_LEN


@pytest.mark.parametrize("data", [
    b"not json", b"\xff\xfe", b"[1, 2]", b'{"type": "OFFER", "version": 3, "nonce": "0123456789abcdef"}',
    b'{"type": "DISCOVER", "version": 3, "nonce": "short"}', b'{"type": "DISCOVER", "version": "3", '
    b'"nonce": "0123456789abcdef"}', b'{"type": "DISCOVER", "version": 3}',
    json.dumps({"type": "DISCOVER", "version": 3, "nonce": "0123456789abcdef",
                "pad": "x" * config.DISCOVERY_MAX_BYTES}).encode(),
])
def test_bad_discover_datagrams_are_rejected(data: bytes) -> None:
    assert decode(data, DISCOVER) is None


def test_offer_with_bad_port_is_rejected() -> None:
    offer = make_offer(new_nonce(), "S", 5555, 0, 12, "LOBBY")
    offer["tcp_port"] = 70000
    assert decode(json.dumps(offer).encode(), OFFER) is None


def test_broadcast_addresses_cover_each_lan() -> None:
    assert broadcast_addresses(["192.168.0.102", "10.1.2.3", "192.168.0.7"]) == \
        ["255.255.255.255", "10.1.2.255", "192.168.0.255"]


@pytest.mark.parametrize("text, expected", [
    ("192.168.0.5", ("192.168.0.5", config.DEFAULT_PORT)), (" 192.168.0.5:6000 ", ("192.168.0.5", 6000)),
    ("labpc:5555", ("labpc", 5555)), ("", None), ("1.2.3.4:", None), ("1.2.3.4:99999", None),
    ("1.2.3.4:abc", None), ("a b:5555", None),
])
def test_parse_manual_address(text: str, expected) -> None:
    assert parse_address(text) == expected


# ---- against a real server -----------------------------------------------------------------
def test_search_finds_the_server_by_unicast(server: GameServer) -> None:
    found = discover_servers(port=server.discovery.port, targets=[lan_host()])
    assert len(found) == 1
    s = found[0]
    assert (s.host, s.tcp_port, s.name, s.players, s.phase) == (lan_host(), server.port, server.name, 0, "LOBBY")
    assert s.compatible


def test_offer_shows_current_player_count(server: GameServer) -> None:
    sock, _ = raw_hello(server.port, {"name": "Counted"})
    try:
        assert discover_servers(port=server.discovery.port, targets=[lan_host()])[0].players == 1
    finally:
        sock.close()


@pytest.mark.skipif(bool(os.environ.get("CYBERHEIST_NO_BROADCAST")), reason="no broadcast on this network")
def test_search_finds_the_server_by_broadcast(server: GameServer) -> None:
    found = discover_servers(port=server.discovery.port)     # default targets: the broadcast addresses
    assert [(s.tcp_port, s.name) for s in found] == [(server.port, server.name)]   # one entry, not one per target


def test_garbage_is_ignored_and_server_keeps_answering(server: GameServer) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for junk in (b"hello", b"{}", b"x" * 2000):
            sock.sendto(junk, (lan_host(), server.discovery.port))
    assert discover_servers(port=server.discovery.port, targets=[lan_host()])
    assert server.game_thread.is_alive()


def test_responder_rate_limits_one_source(server: GameServer) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(0.5)
        for _ in range(3 * config.DISCOVERY_RATE_LIMIT):
            sock.sendto(encode(make_discover(new_nonce())), (lan_host(), server.discovery.port))
        replies = 0
        try:
            while True:
                sock.recvfrom(config.DISCOVERY_MAX_BYTES)
                replies += 1
        except TimeoutError:
            pass
    assert replies == config.DISCOVERY_RATE_LIMIT


def test_offer_with_wrong_nonce_is_ignored() -> None:
    """A stray OFFER (old search, or someone else's) must not show up in the list."""
    fake = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    fake.bind((config.DEFAULT_BIND_HOST, 0))
    fake.settimeout(2.0)

    def answer_wrongly() -> None:
        try:
            _, addr = fake.recvfrom(config.DISCOVERY_MAX_BYTES)
            fake.sendto(encode(make_offer("0" * 16, "Imposter", 5555, 0, 12, "LOBBY")), addr)
        except OSError:
            pass

    thread = threading.Thread(target=answer_wrongly)
    thread.start()
    try:
        assert discover_servers(timeout=0.5, port=fake.getsockname()[1], targets=[lan_host()]) == []
    finally:
        thread.join()
        fake.close()


def test_discovery_can_be_turned_off() -> None:
    srv = GameServer(config.DEFAULT_BIND_HOST, 0, discovery_port=None)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    assert srv.ready.wait(5.0)
    try:
        assert srv.discovery is None
    finally:
        srv.stop_event.set()
        thread.join(5.0)


def test_taken_discovery_port_does_not_stop_the_server() -> None:
    blocker = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    blocker.bind((config.DEFAULT_BIND_HOST, 0))
    srv = GameServer(config.DEFAULT_BIND_HOST, 0, discovery_port=blocker.getsockname()[1])
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        assert srv.ready.wait(5.0) and srv.discovery is None   # TCP still serves; only discovery is off
        sock, welcome = raw_hello(srv.port, {"name": "StillWorks"})
        sock.close()
        assert welcome["type"] == "WELCOME"
    finally:
        srv.stop_event.set()
        thread.join(5.0)
        blocker.close()
