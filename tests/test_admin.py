"""M3 admin console: commands go through a queue to the game loop; kicks invalidate the token."""
from __future__ import annotations

import io
import os
import socket
from typing import Any

from client.network import NetworkClient
from common.protocol import MessageReader
from server.server import GameServer
from tests.conftest import lan_host, raw_hello, wait_for


def read_until(sock: socket.socket, msg_type: str, **match: Any) -> dict[str, Any]:
    """Read messages until one of `msg_type` whose data contains `match` arrives."""
    reader = MessageReader(sock)
    while True:
        message = reader.read()
        if message["type"] == msg_type and all(message["data"].get(k) == v for k, v in match.items()):
            return message


def run(server: GameServer, line: str) -> None:
    """Type a command, as the stdin thread would; the game loop runs it before its next tick."""
    server.admin.submit(line)
    assert wait_for(lambda: server.admin.lines.empty())


def test_kick_sends_error_and_invalidates_the_token(server: GameServer) -> None:
    watcher, _ = raw_hello(server.port, {"name": "Watcher"})
    sock, welcome = raw_hello(server.port, {"name": "Mallory"})
    pid, token = welcome["data"]["player_id"], welcome["data"]["token"]
    run(server, "kick Mallory spamming chat")
    error = read_until(sock, "ERROR")
    sock.close()                                                      # like a real client: close at once
    assert error["data"] == {"code": "kicked", "reason": "Kicked by the admin: spamming chat"}
    leave = read_until(watcher, "EVENT", kind="leave")              # others see why, whoever closed first
    assert leave["data"]["reason"] == "kicked (spamming chat)"
    assert wait_for(lambda: pid not in server.game.players)           # no held slot
    assert token not in server.sessions and server.totals["admin_kicks"] == 1
    sock2, again = raw_hello(server.port, {"name": "Mallory", "token": token, "reconnect": True})
    sock2.close()
    watcher.close()
    assert again["type"] == "ERROR" and again["data"]["code"] == "token_expired"   # can't auto-resume


def test_kicked_network_client_stops_cleanly_and_forgets_its_session(server: GameServer, tmp_path) -> None:
    session = tmp_path / "session_Kim.json"
    client = NetworkClient(lan_host(), server.port, "Kim", session_path=session)
    try:
        welcome = client.connect()
        assert session.exists()
        run(server, f"kick {welcome['player_id']}")
        assert wait_for(lambda: client.error is not None)
        assert "Kicked by the admin" in client.error and client.reconnects == 0
        assert not session.exists()                                   # no auto-resume next start
    finally:
        client.close("test over")


def test_kick_a_held_slot(server: GameServer) -> None:
    sock, welcome = raw_hello(server.port, {"name": "Away"})
    pid, token = welcome["data"]["player_id"], welcome["data"]["token"]
    sock.close()                                                      # abrupt: the slot is held
    assert wait_for(lambda: pid in server.game.players and not server.game.players[pid].connected)
    run(server, f"kick {pid}")
    assert pid not in server.game.players and token not in server.sessions


def test_start_end_say_from_the_console(server: GameServer) -> None:
    a, wa = raw_hello(server.port, {"name": "Ann"})
    b, _ = raw_hello(server.port, {"name": "Ben"})
    try:
        run(server, "/say  server restarts in 5 minutes ")               # a leading / is fine
        chat = read_until(a, "CHAT")
        assert chat["data"] == {"team": None, "sender": "SERVER", "sender_id": None,
                                "text": "server restarts in 5 minutes"}
        run(server, "start")                                          # nobody READY, nobody on a team
        assert server.game.phase == "MATCH"
        assert {p.team for p in server.game.players.values()} == {"RED", "BLUE"}
        read_until(a, "MATCH_START")
        run(server, "end")
        end = read_until(a, "MATCH_END")
        assert end["data"]["reason"] == "admin" and end["data"]["winner"] == "DRAW"
        assert server.admin.execute("end") == ["Can't end: no match is running"]
    finally:
        a.close()
        b.close()


def test_list_and_stats(server: GameServer) -> None:
    sock, welcome = raw_hello(server.port, {"name": "Lister"})
    try:
        rows = server.admin.execute("list")
        assert rows[0].startswith("1 player(s), phase LOBBY")
        assert "Lister" in rows[2] and "hacker" in rows[2] and "connected" in rows[2]
        assert server.admin.execute("players") == server.admin.execute("list")   # alias
        stats = server.admin.execute("stats")
        assert "Hz" in stats[0] and "clients 1 online, 0 held" in stats[1] and "dropped inputs" in stats[2]
    finally:
        sock.close()


def test_bad_commands_print_usage_and_never_crash(server: GameServer, monkeypatch) -> None:
    admin = server.admin
    assert admin.execute("frobnicate now")[0] == "Unknown command 'frobnicate'. Commands:"
    assert admin.execute("kick") == ["Usage: kick <id|name> [reason] - remove a player; their token stops working"]
    assert admin.execute("kick 999")[0].startswith("No player '999'")
    assert admin.execute("say")[0].startswith("Usage: say")
    assert admin.execute("say " + "x" * 500)[0].startswith("Not sent")
    assert admin.execute("   ") == []
    monkeypatch.setattr(server.game, "force_start", lambda: 1 / 0)    # a bug inside a command
    assert admin.execute("start")[0].startswith("Command failed")
    tick = server.game.tick
    assert wait_for(lambda: server.game.tick > tick + 5)              # the game loop is still running


def test_stdin_thread_feeds_the_game_loop(server: GameServer) -> None:
    sock, _ = raw_hello(server.port, {"name": "Reader"})
    try:
        server.admin.stream = io.StringIO("help\n\nsay typed in the terminal\n")
        server.admin.start()
        chat = read_until(sock, "CHAT")
        assert chat["data"]["text"] == "typed in the terminal"
    finally:
        sock.close()


def test_a_blocked_stdin_never_stalls_the_tick_loop(server: GameServer) -> None:
    read_end, write_end = os.pipe()               # nothing is ever written: the reader blocks
    with os.fdopen(read_end) as stream:
        server.admin.stream = stream
        server.admin.start()
        tick = server.game.tick
        assert wait_for(lambda: server.game.tick >= tick + 20, timeout=3.0)   # 20 ticks ~ 1 s
        os.close(write_end)                       # EOF: the console thread ends
        server.admin.thread.join(2.0)
