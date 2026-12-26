"""M3 Tab scoreboard: SCOREBOARD at 1 Hz in a match, with every player's stats and ping."""
from __future__ import annotations

import os

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import pygame  # noqa: E402

from common import config  # noqa: E402
from server.server import GameServer  # noqa: E402
from tests.conftest import raw_hello_with_sender, wait_for  # noqa: E402
from tests.test_admin import read_until, run  # noqa: E402
from tests.test_game_rules import make_raider  # noqa: E402


def test_scoreboard_rows_hold_every_players_stats() -> None:
    game, raider, defender = make_raider()
    raider.kills, raider.captures, defender.deaths = 2, 1, 2
    game.disconnect_player(defender.player_id)                 # a held slot still has a row
    rows = {r["name"]: r for r in game.scoreboard()}
    assert rows["Raider"] == {"id": raider.player_id, "name": "Raider", "team": "RED", "class": "hacker",
                              "kills": 2, "deaths": 0, "captures": 1, "returns": 0, "connected": True}
    assert rows["Defender"]["deaths"] == 2 and rows["Defender"]["connected"] is False


def test_server_sends_scoreboard_with_ping_once_a_second_in_a_match(server: GameServer) -> None:
    sock, sender, welcome = raw_hello_with_sender(server.port, {"name": "Tabby"})
    try:
        sender.send("PING", {"t": 0.0, "rtt_ms": 12.3})          # the client's measured RTT
        assert wait_for(lambda: server.clients[welcome["data"]["player_id"]].rtt_ms == 12.3)
        run(server, "start")
        board = read_until(sock, "SCOREBOARD")
        (row,) = board["data"]["players"]
        assert row["name"] == "Tabby" and row["ping"] == 12 and row["kills"] == 0 and row["team"] in config.TEAMS
    finally:
        sock.close()


def test_scoreboard_draws_with_and_without_rows() -> None:
    from client.hud import Hud
    pygame.init()
    screen = pygame.display.set_mode((config.SCREEN_WIDTH, config.SCREEN_HEIGHT))
    hud = Hud()
    hud.draw_scoreboard(screen, [], 1)                         # before the first SCOREBOARD
    rows = [{"id": i, "name": f"P{i}", "team": config.TEAMS[i % 2], "class": "ghost", "kills": i, "deaths": 1,
             "captures": 0, "returns": 0, "ping": None if i == 3 else 20, "connected": i != 4} for i in range(12)]
    hud.draw_scoreboard(screen, rows, 1)
