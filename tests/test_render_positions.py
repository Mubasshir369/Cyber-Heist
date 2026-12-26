"""Client drawing: everything attached to a player follows that player's drawn position.

Runs pygame headless (SDL dummy driver). The STATE comes from a real GameState snapshot.
"""
from __future__ import annotations

import os
import random

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import pygame  # noqa: E402  (the driver must be chosen before pygame starts)
import pytest  # noqa: E402

from client.main import GameView  # noqa: E402
from client.player_sprite import PlayerPainter  # noqa: E402
from common import config  # noqa: E402
from server.game_state import GameState  # noqa: E402

OPEN_FLOOR = (675.0, 275.0)   # open floor with room to the right
STEPS = 4                     # predicted inputs not yet in any STATE (~52 px ahead of the server)


@pytest.fixture(scope="module")
def screen() -> pygame.Surface:
    pygame.init()
    yield pygame.display.set_mode((config.SCREEN_WIDTH, config.SCREEN_HEIGHT))
    pygame.quit()


def match_with_carrier() -> tuple[GameState, dict]:
    """Me (RED) on open floor carrying a BLUE core, and one BLUE player; returns the game and a STATE."""
    game = GameState(random.Random(2))
    me, other = game.add_player("Me", "RED"), game.add_player("Other", "BLUE")
    game.start_match()
    me.x, me.y = OPEN_FLOOR
    core = next(c for c in game.cores.values() if c.team == "BLUE")
    core.state, core.carrier_id, me.carrying = "carried", me.player_id, core.core_id
    core.x, core.y = me.x, me.y
    me.download = None
    return game, {**game.snapshot(), "ack_input": 0}


def ring_below(surface: pygame.Surface, center: tuple[int, int]) -> bool:
    """Is the carrier ring (exact COLOR_CORE) just below this point, where only the ring can be?"""
    x, y = center
    r = config.CARRIER_RING_RADIUS
    return any(tuple(surface.get_at((x, y + dy)))[:3] == config.COLOR_CORE for dy in range(r - 2, r + 6))


def test_my_overlays_follow_the_predicted_position(screen: pygame.Surface) -> None:
    game, state = match_with_carrier()
    view = GameView(screen, {"player_id": 1, "team": "RED", "map": config.MAP_NAME, "phase": "MATCH"}, "Me")
    view.handle({"type": "STATE", "data": state})
    for seq in range(1, STEPS + 1):                      # walk right; the server hasn't seen these yet
        view.predictor.apply_input(seq, 1.0, 0.0)
    view.draw(None, alpha=1.0)
    drawn = view.me(view.view_state)
    server_me = view.me()
    assert drawn["x"] > server_me["x"] + 40              # drawn ahead of the raw STATE position
    assert drawn["carrying"] == server_me["carrying"]    # values from the newest STATE
    cam = view.camera
    at_sprite = (round(drawn["x"] - cam[0]), round(drawn["y"] - cam[1]))
    at_state = (round(server_me["x"] - cam[0]), round(server_me["y"] - cam[1]))
    assert ring_below(screen, at_sprite)                 # the carrier ring is around my sprite...
    assert not ring_below(screen, at_state)              # ...not where the STATE says the core is


def test_my_aim_is_the_mouse_now_not_the_old_state(screen: pygame.Surface) -> None:
    game, state = match_with_carrier()
    state["players"][0]["aim"] = 3.0                     # the server still has an old aim
    view = GameView(screen, {"player_id": 1, "team": "RED", "map": config.MAP_NAME, "phase": "MATCH"}, "Me")
    view.handle({"type": "STATE", "data": state})
    view.draw(None, alpha=1.0)
    view.draw(None, alpha=1.0)                           # the second frame has the right camera
    mouse_x, mouse_y = pygame.mouse.get_pos()
    drawn = view.me(view.view_state)
    sx, sy = drawn["x"] - view.camera[0], drawn["y"] - view.camera[1]
    import math
    assert drawn["aim"] == pytest.approx(math.atan2(mouse_y - sy, mouse_x - sx))


def test_effects_start_from_what_changed(screen: pygame.Surface) -> None:
    painter = PlayerPainter()
    p = {"id": 7, "hp": 100, "alive": True}
    painter.update([p], now=1.0)
    painter.update([dict(p, hp=80)], now=2.0)            # hit
    assert painter.fx[7].hit_at == 2.0
    painter.update([dict(p, hp=0, alive=False)], now=3.0)
    assert painter.fx[7].died_at == 3.0 and painter.fx[7].hit_at == 2.0   # dying is a fade, not a flash
    painter.update([dict(p, hp=100)], now=6.0)
    assert painter.fx[7].spawned_at == 6.0
    painter.update([], now=7.0)                          # left: forgotten
    assert 7 not in painter.fx


def test_twelve_players_draw_quickly(screen: pygame.Surface) -> None:
    """Cheap enough for 60 FPS: 12 walking, turning humanoids (bodies, legs, labels, a carrier) well
    under a frame's budget, including building rotated sprites for aims not seen before."""
    import time
    from client.renderer import WorldRenderer
    from common.map_data import load_map
    game = GameState(random.Random(3))
    for i in range(12):
        game.add_player(f"Player{i}", config.TEAMS[i % 2])
    game.start_match()
    state = game.snapshot()
    state["players"][0]["carrying"] = state["cores"][0]["id"]
    renderer = WorldRenderer(load_map(config.MAP_NAME))
    rng = random.Random(4)
    renderer.draw(screen, (0.0, 0.0), state, 1)          # warm the label cache
    start = time.perf_counter()
    frames = 60
    for _ in range(frames):                              # everyone walks and turns: legs swing, new aim
        for p in state["players"]:                       # steps get built into the cache as they appear
            p["aim"] = rng.uniform(-3.14, 3.14)
            p["x"] += 4
        renderer.draw(screen, (0.0, 0.0), state, 1)
    per_frame = (time.perf_counter() - start) / frames
    assert per_frame < 1 / config.CLIENT_FPS / 2         # half a 60 FPS frame, map blit included
