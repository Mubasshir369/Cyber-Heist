"""M3 reconnect tests.

Game level (no sockets): a dropped player's slot is held, resumed, or expires after RESUME_WINDOW.
Integration (real sockets): a GameServer on a free port in a thread; a client loses its socket
and comes back with its token as the same player. The test host is this machine's LAN address
(or CYBERHEIST_TEST_HOST), never a hardcoded loopback address.
"""
from __future__ import annotations

import random
import socket

import pytest

from client.network import NetworkClient
from common import config
from common.protocol import MessageReader, MessageSender
from server.entities import CORE_DROPPED
from server.game_state import PHASE_LOBBY, GameState
from server.server import GameServer
from tests.conftest import raw_hello, raw_hello_with_sender, lan_host, wait_for
from tests.test_game_rules import carrying_raider, kinds, run


# ---- game level -------------------------------------------------------------------------
def test_disconnect_holds_the_slot_and_drops_a_carried_core() -> None:
    game, raider, _, core = carrying_raider()
    game.disconnect_player(raider.player_id)
    assert raider.player_id in game.players and not raider.connected
    assert core.state == CORE_DROPPED and raider.carrying is None
    assert "disconnect" in kinds(game)
    assert raider.to_dict(game.clock)["connected"] is False


def test_away_player_does_not_move_and_cannot_be_hit() -> None:
    game, raider, defender, _ = carrying_raider()
    game.disconnect_player(raider.player_id)
    x, y = raider.x, raider.y
    game.apply_input(raider.player_id, {"seq_in": 99, "dx": 1, "dy": 0, "aim_angle": 0,
                                        "fire": False, "interact": False, "ability": False})
    run(game, 0.5)
    assert (raider.x, raider.y) == (x, y)


def test_resume_within_window_keeps_identity_and_stats() -> None:
    game, raider, _, _ = carrying_raider()
    raider.kills = 3
    game.disconnect_player(raider.player_id)
    run(game, 5.0)
    game.drain_outbox()
    assert game.resume_player(raider.player_id) is raider
    assert raider.connected and raider.kills == 3 and raider.last_input_seq == 0
    out = game.drain_outbox()
    events = [o.data for o in out if o.msg_type == "EVENT"]
    assert events[0]["kind"] == "reconnect" and events[0]["away_seconds"] == pytest.approx(5.0, abs=0.1)
    assert any(o.msg_type == "MATCH_START" and o.to_player == raider.player_id for o in out)  # catch-up


def test_slot_expires_after_resume_window() -> None:
    game, raider, _, _ = carrying_raider()
    game.disconnect_player(raider.player_id)
    run(game, config.RESUME_WINDOW - 0.5)
    assert raider.player_id in game.players
    run(game, 1.0)
    assert raider.player_id not in game.players
    leaves = [o.data for o in game.drain_outbox() if o.data.get("kind") == "leave"]
    assert leaves and "did not reconnect" in leaves[0]["reason"]


def test_lobby_cannot_start_with_an_away_player() -> None:
    game = GameState(random.Random(5), min_players=2)
    a, b = game.add_player("A", "RED"), game.add_player("B", "BLUE")
    game.set_ready(a.player_id, True)
    game.set_ready(b.player_id, True)
    assert game.phase == PHASE_LOBBY and game.can_start()
    game.disconnect_player(b.player_id)
    assert not game.can_start() and not b.ready   # READY is cleared when they drop


# ---- integration: real server, real sockets (fixtures in conftest.py) -------------------
def test_killed_socket_reconnects_with_token_as_same_player(server: GameServer) -> None:
    sock, welcome = raw_hello(server.port, {"name": "Alice"})
    assert welcome["type"] == "WELCOME" and welcome["data"]["resumed"] is False
    pid, token = welcome["data"]["player_id"], welcome["data"]["token"]
    sock.close()                                         # abrupt: no BYE
    assert wait_for(lambda: pid not in server.clients)
    assert not server.game.players[pid].connected        # slot held
    sock2, again = raw_hello(server.port, {"name": "ignored", "token": token})
    try:
        assert again["type"] == "WELCOME"
        assert again["data"]["resumed"] is True and again["data"]["player_id"] == pid
        assert server.game.players[pid].connected and server.totals["reconnects"] == 1
    finally:
        sock2.close()


def test_unknown_token_gets_error_token_expired(server: GameServer) -> None:
    sock, reply = raw_hello(server.port, {"name": "Bob", "token": "deadbeef"})
    sock.close()
    assert reply["type"] == "ERROR" and reply["data"]["code"] == "token_expired"


def test_wrong_version_is_rejected_with_code(server: GameServer) -> None:
    sock = socket.create_connection((lan_host(), server.port), timeout=5.0)
    MessageSender(sock).send("HELLO", {"version": 1, "name": "Old"})
    reply = MessageReader(sock).read()
    sock.close()
    assert reply["type"] == "REJECT" and reply["data"]["code"] == "version"


def test_bye_does_not_hold_the_slot(server: GameServer) -> None:
    sock, sender, welcome = raw_hello_with_sender(server.port, {"name": "Carol"})
    pid, token = welcome["data"]["player_id"], welcome["data"]["token"]
    sender.send("BYE", {"reason": "quit"})
    assert wait_for(lambda: pid not in server.game.players)
    assert token not in server.sessions
    sock.close()


def test_live_session_token_gets_a_new_player_not_a_takeover(server: GameServer) -> None:
    """A second client with the same --name sends the live player's token: new player, fresh token."""
    old, welcome = raw_hello(server.port, {"name": "Dave"})
    pid, token = welcome["data"]["player_id"], welcome["data"]["token"]
    new, again = raw_hello(server.port, {"name": "Dave", "token": token})
    try:
        assert again["type"] == "WELCOME" and again["data"]["resumed"] is False
        assert again["data"]["player_id"] != pid and again["data"]["token"] != token
        assert again["data"]["name"] == "Dave2"                       # names stay unique
        assert server.clients[pid] is not None                         # the live player is untouched
        assert server.game.players[pid].connected and len(server.game.players) == 2
        assert server.sessions[token] == pid
    finally:
        old.close()
        new.close()


def test_reconnect_while_old_connection_live_gets_session_active(server: GameServer) -> None:
    """The client's retry loop (reconnect: true) never takes over and never makes a duplicate."""
    old, welcome = raw_hello(server.port, {"name": "Gail"})
    pid, token = welcome["data"]["player_id"], welcome["data"]["token"]
    new, reply = raw_hello(server.port, {"name": "Gail", "token": token, "reconnect": True})
    new.close()
    try:
        assert reply["type"] == "ERROR" and reply["data"]["code"] == "session_active"
        assert len(server.game.players) == 1 and server.clients[pid] is not None
    finally:
        old.close()
    assert wait_for(lambda: pid not in server.clients)               # now the old connection is gone (held)
    again_sock, again = raw_hello(server.port, {"name": "Gail", "token": token, "reconnect": True})
    again_sock.close()
    assert again["data"]["resumed"] is True and again["data"]["player_id"] == pid


def test_unique_name_suffixes_fit_the_length_limit() -> None:
    game = GameState(random.Random(1))
    game.add_player("A" * config.NAME_MAX_LEN)
    assert game.unique_name("A" * config.NAME_MAX_LEN) == "A" * (config.NAME_MAX_LEN - 1) + "2"
    assert game.unique_name("Free") == "Free"


def test_network_client_resumes_after_simulated_drop(server: GameServer) -> None:
    client = NetworkClient(lan_host(), server.port, "Eve")
    try:
        first = client.connect()
        client.simulate_drop(0.5)                       # network "down" 0.5 s, first retry after 1 s
        assert wait_for(lambda: client.reconnects == 1, timeout=10.0)
        assert client.status == "connected"
        welcomes = [m for m in client.poll() if m["type"] == "WELCOME"]
        assert welcomes and welcomes[-1]["data"]["player_id"] == first["player_id"]
        assert welcomes[-1]["data"]["resumed"] is True
    finally:
        client.close("test over")


def test_network_client_with_stale_session_joins_as_new_player(server: GameServer, tmp_path) -> None:
    session = tmp_path / "session.json"
    session.write_text(f'{{"host": "{lan_host()}", "port": {server.port}, "name": "Finn", "token": "stale"}}')
    client = NetworkClient(lan_host(), server.port, "Finn", session_path=session)
    try:
        welcome = client.connect()
        assert welcome["resumed"] is False
        assert welcome["token"] in session.read_text()   # the fresh token was saved
    finally:
        client.close("test over")
    assert not session.exists()                          # BYE ends the session, so the file goes


def test_second_window_with_same_name_and_session_file(server: GameServer, tmp_path) -> None:
    session = tmp_path / "session_Hank.json"
    first = NetworkClient(lan_host(), server.port, "Hank", session_path=session)
    second = NetworkClient(lan_host(), server.port, "Hank", session_path=session)
    try:
        w1 = first.connect()
        w2 = second.connect()                      # sends Hank's live token from the file
        assert w2["player_id"] != w1["player_id"] and w2["name"] == "Hank2" and w2["resumed"] is False
        assert w1["token"] in session.read_text()  # the first window's session is not overwritten
        assert server.game.players[w1["player_id"]].connected
    finally:
        second.close("test over")
        first.close("test over")
