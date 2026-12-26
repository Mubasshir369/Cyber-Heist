"""M3 fog of war: the server only sends enemies a teammate can see (range + line of sight)."""
from __future__ import annotations

import math
import random

from common import config
from common.physics import box_hits_wall, segment_wall_t
from server.entities import Bullet, Firewall
from server.game_state import GameState
from tests.conftest import raw_hello, wait_for
from tests.test_admin import read_until, run
from tests.test_game_rules import GAME_MAP

VIEW = (675.0, 275.0)          # open floor: 450 px free to the right


def match(n_red: int = 1, n_blue: int = 1) -> tuple[GameState, list, list]:
    game = GameState(random.Random(6))
    red = [game.add_player(f"R{i}", "RED") for i in range(n_red)]
    blue = [game.add_player(f"B{i}", "BLUE") for i in range(n_blue)]
    game.start_match()
    return game, red, blue


def free(x: float, y: float) -> bool:
    return not box_hits_wall(GAME_MAP, x, y, config.PLAYER_RADIUS)


def hidden_spot() -> tuple[float, float]:
    """A free floor point within VISION_RANGE of VIEW, but behind a wall."""
    for r in range(150, int(config.VISION_RANGE) - 20, 25):
        for deg in range(0, 360, 5):
            x, y = VIEW[0] + r * math.cos(math.radians(deg)), VIEW[1] + r * math.sin(math.radians(deg))
            if free(x, y) and segment_wall_t(GAME_MAP, *VIEW, x, y, step=config.FOG_LOS_STEP) is not None:
                return x, y
    raise AssertionError("no wall near VIEW")


def test_enemy_in_range_with_line_of_sight_is_visible() -> None:
    game, (red,), (blue,) = match()
    red.x, red.y = VIEW
    blue.x, blue.y = VIEW[0] + 300, VIEW[1]
    assert blue.player_id in game.visible_player_ids("RED")
    blue.x = VIEW[0] + config.VISION_RANGE + 50                  # too far (still clear floor? doesn't matter)
    assert blue.player_id not in game.visible_player_ids("RED")


def test_walls_block_line_of_sight() -> None:
    game, (red,), (blue,) = match()
    red.x, red.y = VIEW
    blue.x, blue.y = hidden_spot()
    assert math.hypot(blue.x - red.x, blue.y - red.y) < config.VISION_RANGE
    assert blue.player_id not in game.visible_player_ids("RED")


def test_firewalls_block_line_of_sight_while_active() -> None:
    game, (red,), (blue,) = match()
    red.x, red.y = VIEW
    blue.x, blue.y = VIEW[0] + 300, VIEW[1]
    t = GAME_MAP.tile
    tiles = ((int((VIEW[0] + 150) // t), int(VIEW[1] // t)),)
    game.firewalls.append(Firewall(1, blue.player_id, "BLUE", tiles, until_tick=game.tick + 10))
    assert blue.player_id not in game.visible_player_ids("RED")
    game.tick += 10                                              # expired
    assert blue.player_id in game.visible_player_ids("RED")


def test_any_teammate_can_see_but_dead_or_away_ones_cannot() -> None:
    game, (r0, r1), (blue,) = match(2, 1)
    r0.x, r0.y = 3000, 3000                                      # far away
    r1.x, r1.y = VIEW
    blue.x, blue.y = VIEW[0] + 300, VIEW[1]
    assert blue.player_id in game.visible_player_ids("RED")      # r1 sees for the team
    r1.alive = False
    assert blue.player_id not in game.visible_player_ids("RED")
    r1.alive, r1.connected = True, False
    assert blue.player_id not in game.visible_player_ids("RED")


def test_own_team_and_carriers_are_always_sent() -> None:
    game, (red,), (b0, b1) = match(1, 2)
    red.x, red.y = VIEW
    b0.x, b0.y = b1.x, b1.y = 3000, 3000
    core = next(c for c in game.cores.values() if c.team == "RED")
    b1.carrying = core.core_id
    view = game.fog_view(game.snapshot(), "BLUE")
    assert {p["id"] for p in view["players"]} == {b0.player_id, b1.player_id}      # (red hidden from BLUE)
    seen_by_red = {p["id"] for p in game.fog_view(game.snapshot(), "RED")["players"]}
    assert seen_by_red == {red.player_id, b1.player_id}           # the carrier, never b0


def test_enemy_bullets_only_near_a_viewer() -> None:
    game, (red,), (blue,) = match()
    red.x, red.y = VIEW
    game.bullets = [Bullet(1, blue.player_id, "BLUE", VIEW[0] + 100, VIEW[1], 0.0, 0.0, 1.0),
                    Bullet(2, blue.player_id, "BLUE", 4000, 100, 0.0, 0.0, 1.0),
                    Bullet(3, red.player_id, "RED", 4000, 100, 0.0, 0.0, 1.0)]
    view = game.fog_view(game.snapshot(), "RED")
    assert [b["id"] for b in view["bullets"]] == [1, 3]
    assert view["walls"] == game.snapshot()["walls"] and view["cores"] == game.snapshot()["cores"]


def test_server_filters_state_per_team(server) -> None:
    a, _ = raw_hello(server.port, {"name": "Ann"})
    b, _ = raw_hello(server.port, {"name": "Ben"})
    try:
        run(server, "start")                                     # Ann and Ben end up on different teams
        assert wait_for(lambda: server.game.phase == "MATCH")
        with server.lock:                                        # bases are far apart: no line of sight
            ann = next(p for p in server.game.players.values() if p.name == "Ann")
        state = read_until(a, "STATE")
        names = {p["name"] for p in state["data"]["players"]}
        assert names == {"Ann"} and ann.team in config.TEAMS
    finally:
        a.close()
        b.close()
