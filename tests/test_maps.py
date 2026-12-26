"""M4 maps: every map is fair and playable; lobby map vote, admin `map` and MATCH_START `map`."""
from __future__ import annotations

import os
import random
from collections import deque

import pytest

from common import config
from common.map_data import MAPS, MAP_TITLES, TURRET_CHARS, GameMap, load_map
from common.physics import box_hits_wall
from common.protocol import MessageReader
from server.game_state import PHASE_LOBBY, PHASE_MATCH, GameState
from server.server import GameServer
from tests.conftest import raw_hello_with_sender, wait_for

SWAP = str.maketrans("RBrbqp", "BRbrpq")


def reachable_tiles(game_map: GameMap, start: tuple[int, int]) -> set[tuple[int, int]]:
    """Floor tiles reachable from `start` by walking (4 directions: a player can't squeeze diagonally)."""
    seen, todo = {start}, deque([start])
    while todo:
        c, r = todo.popleft()
        for n in ((c + 1, r), (c - 1, r), (c, r + 1), (c, r - 1)):
            if n not in seen and not game_map.is_solid_tile(*n):
                seen.add(n)
                todo.append(n)
    return seen


@pytest.mark.parametrize("name", list(MAPS))
def test_map_is_mirror_symmetric(name: str) -> None:
    """The right half is the left half mirrored with RED and BLUE swapped: fair by construction."""
    rows = MAPS[name]
    for row in rows:
        assert row == row[::-1].translate(SWAP)
    m = load_map(name)
    assert len(m.spawn_points("RED")) == len(m.spawn_points("BLUE")) >= config.MAX_PLAYERS
    rx, ry = m.terminal("RED")
    bx, by = m.terminal("BLUE")
    assert ry == by and rx == pytest.approx(m.width - bx)


@pytest.mark.parametrize("name", list(MAPS))
def test_map_is_closed_and_has_everything(name: str) -> None:
    m = load_map(name)
    assert name in MAP_TITLES and m.name == name
    assert all(m.rows[0][c] == "#" == m.rows[-1][c] for c in range(m.cols))
    assert all(row[0] == "#" == row[-1] for row in m.rows)
    for team in config.TEAMS:
        assert m.in_base(team, *m.terminal(team))
        assert not m.is_solid_at(*m.terminal(team))
        pads = sum(row.count(TURRET_CHARS[team]) for row in m.rows)
        assert pads <= 1                                    # one turret per base (no pad: computed spot)


@pytest.mark.parametrize("name", list(MAPS))
def test_bases_terminals_and_turrets_are_reachable(name: str) -> None:
    m = load_map(name)
    start = m.tile_of(*m.spawn_points("RED")[0])
    walkable = reachable_tiles(m, start)
    game = GameState(random.Random(1), map_name=name)
    game.reset_turrets()
    for team in config.TEAMS:
        assert m.tile_of(*m.terminal(team)) in walkable
        assert all(m.tile_of(*pt) in walkable for pt in m.spawn_points(team))
        turret = game.turrets[team]
        assert m.in_base(team, turret.x, turret.y) and not m.is_solid_at(turret.x, turret.y)
        assert m.tile_of(turret.x, turret.y) in walkable


@pytest.mark.parametrize("name", list(MAPS))
def test_no_spawn_inside_a_wall(name: str) -> None:
    m = load_map(name)
    for team in config.TEAMS:
        for x, y in m.spawn_points(team):
            assert not box_hits_wall(m, x, y, config.PLAYER_RADIUS)
            assert m.in_base(team, x, y)


def lobby_game(server_map: str = "heist_v1") -> tuple[GameState, list]:
    game = GameState(random.Random(4), map_name=server_map)
    players = [game.add_player(f"P{i}", config.TEAMS[i % 2]) for i in range(4)]
    game.drain_outbox()
    return game, players


def test_majority_wins_and_ties_go_to_the_server_map() -> None:
    game, (a, b, c, d) = lobby_game()
    assert game.lobby_map() == "heist_v1"                    # nobody voted
    game.vote_map(a.player_id, "rooftops")
    assert game.lobby_map() == "rooftops"
    game.vote_map(b.player_id, "heist_v1")
    assert game.lobby_map() == "heist_v1"                    # 1-1 tie including the server map
    game.vote_map(b.player_id, "vault_ring")
    assert game.lobby_map() == "rooftops"                    # other tie: first in MAPS order
    game.vote_map(c.player_id, "vault_ring")
    assert game.lobby_map() == "vault_ring"                  # 2-1
    lobby = game.lobby_data()
    assert lobby["map"] == "vault_ring" and lobby["maps"] == list(MAPS)
    assert lobby["votes"]["vault_ring"] == 2 and lobby["votes"]["rooftops"] == 1
    assert {p["id"]: p["vote"] for p in lobby["players"]}[d.player_id] is None


def test_away_players_votes_do_not_count() -> None:
    game, (a, b, *_rest) = lobby_game()
    game.vote_map(a.player_id, "server_farm")
    game.disconnect_player(a.player_id)
    assert game.lobby_map() == "heist_v1"


def test_bad_votes_are_refused_with_a_notice() -> None:
    game, (a, *_rest) = lobby_game()
    assert not game.vote_map(a.player_id, "moon_base")
    notice = game.drain_outbox()[-1]
    assert notice.data["kind"] == "notice" and a.map_vote is None
    game.force_start()
    game.drain_outbox()
    assert not game.vote_map(a.player_id, "rooftops")       # lobby only
    assert game.drain_outbox()[-1].data["kind"] == "notice"


def test_match_start_loads_the_pick_and_clears_votes() -> None:
    game, players = lobby_game()
    for p in players[:3]:
        game.vote_map(p.player_id, "server_farm")
    game.drain_outbox()
    game.force_start()
    start = next(m for m in game.drain_outbox() if m.msg_type == "MATCH_START")
    assert start.data["map"] == "server_farm" == game.map_name == game.map.name
    assert all(p.map_vote is None for p in players)
    farm = load_map("server_farm")
    for p in players:                                         # everyone spawned in a base of the new map
        assert farm.in_base(p.team, p.x, p.y)
    assert game.turrets["RED"].x == farm.turret_spot("RED")[0]
    assert {c.x for c in game.cores.values()} == {farm.terminal(t)[0] for t in config.TEAMS}
    game.force_end()
    assert game.phase != PHASE_MATCH and game.map_name == "server_farm"   # stays loaded until the next pick


def test_admin_server_map_clears_votes() -> None:
    game, (a, *_rest) = lobby_game()
    game.vote_map(a.player_id, "rooftops")
    assert game.set_server_map("vault_ring") is None
    assert a.map_vote is None and game.lobby_map() == "vault_ring" and game.phase == PHASE_LOBBY
    assert game.set_server_map("nope") is not None and game.server_map == "vault_ring"


def test_server_map_vote_and_admin_command_over_the_network() -> None:
    """--map, MAP_VOTE (bad type ignored, unknown id refused) and `map <id>`, through a real server."""
    import threading
    srv = GameServer(config.DEFAULT_BIND_HOST, 0, discovery_port=None, map_name="rooftops")
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    assert srv.ready.wait(5.0)
    try:
        sock, sender, welcome = raw_hello_with_sender(srv.port, {"name": "Voter"})
        assert welcome["data"]["map"] == "rooftops"
        reader = MessageReader(sock)
        sender.send("MAP_VOTE", {"map": ["not", "a", "string"]})    # ignored, connection stays open
        sender.send("MAP_VOTE", {"map": "moon_base"})               # notice
        sender.send("MAP_VOTE", {"map": "server_farm"})
        while True:
            message = reader.read()
            if message["type"] == "LOBBY" and message["data"]["map"] == "server_farm":
                break
        srv.admin.submit("map vault_ring")
        assert wait_for(lambda: srv.admin.lines.empty())
        assert wait_for(lambda: srv.game.lobby_map() == "vault_ring")
        lines = srv.admin.execute("map")
        assert any("vault_ring" in line and "votes 0" in line for line in lines)
        assert srv.admin.execute("map a b")[0].startswith("Usage")
        sock.close()
    finally:
        srv.stop_event.set()
        thread.join(5.0)


def test_client_loads_the_map_named_in_match_start() -> None:
    os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    import pygame
    from client.main import GameView
    pygame.init()
    screen = pygame.display.set_mode((config.SCREEN_WIDTH, config.SCREEN_HEIGHT))
    view = GameView(screen, {"player_id": 1, "team": "RED", "map": "heist_v1", "phase": "LOBBY"}, "Me")
    view.handle({"type": "LOBBY", "data": {"players": [{"id": 1, "name": "Me", "team": "RED", "class": "hacker",
                                                        "ready": False, "connected": True, "vote": None}],
                                           "countdown": None, "min_players": 2, "map": "heist_v1",
                                           "maps": list(MAPS), "votes": {}}})
    assert view.lobby_key(pygame.K_v) == ("MAP_VOTE", {"map": list(MAPS)[1]})
    view.hud.draw_lobby(screen, view.lobby, 1)               # preview + vote line draw without errors
    predictor = view.predictor
    view.handle({"type": "MATCH_START", "data": {"duration": 60, "time_left": 60, "overtime": False,
                                                 "map": "rooftops", "players": [], "cores_per_vault": 3}})
    assert view.renderer.map.name == "rooftops" and view.predictor is predictor
    assert view.predictor.map is view.renderer.map
    assert view.hud.kill_feed_top == view.renderer.minimap.rect.bottom + config.KILL_FEED_GAP
    assert view.phase == "MATCH" and PHASE_LOBBY == "LOBBY"
