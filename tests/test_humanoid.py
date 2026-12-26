"""Humanoid players (client drawing only): walk cycle, aim, class looks, hit flash, fades. Headless."""
from __future__ import annotations

import math
import os

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import pygame  # noqa: E402
import pytest  # noqa: E402

from client.player_sprite import PlayerFx, PlayerPainter  # noqa: E402
from common import config  # noqa: E402


@pytest.fixture(scope="module")
def painter() -> PlayerPainter:
    pygame.init()
    pygame.display.set_mode((64, 64))
    return PlayerPainter()


def player(**changes) -> dict:
    p = {"id": 1, "team": "RED", "class": "hacker", "aim": 0.0, "alive": True, "hp": 100, "max_hp": 100,
         "carrying": None, "protected": False, "stun": 0, "name": "Ann", "download": None, "hack": None}
    return {**p, **changes}


def test_feet_swing_while_walking_and_stand_still_when_idle(painter: PlayerPainter) -> None:
    fx = PlayerFx(100, True)
    t, x = 0.0, 100.0
    for _ in range(30):                                   # walking right at 260 px/s, 60 FPS
        painter._walk(fx, (round(x), 200), t)
        t, x = t + 1 / 60, x + 260 / 60
    assert fx.walk_amp > 0.9 and fx.move_angle == pytest.approx(0.0)
    assert fx.walk_phase != 0.0
    painter._walk(fx, (round(x), 200), t)                 # the last step lands; from here on: standing
    phase = fx.walk_phase
    for _ in range(60):                                   # standing still for 1 s
        t += 1 / 60
        painter._walk(fx, (round(x), 200), t)
    assert fx.walk_amp < 0.01 and fx.walk_phase == phase  # swing faded out, legs frozen in place


def test_walk_cycle_follows_distance_and_ignores_teleports(painter: PlayerPainter) -> None:
    fx = PlayerFx(100, True)
    painter._walk(fx, (0, 0), 0.0)
    painter._walk(fx, (round(config.HUMAN_STRIDE / 4), 0), 0.05)   # a quarter stride
    assert fx.walk_phase == pytest.approx(math.tau / 4)
    painter._walk(fx, (2000, 0), 0.1)                     # respawn jump: not a step
    assert fx.walk_phase == pytest.approx(math.tau / 4)


def test_cached_aim_is_within_half_a_step(painter: PlayerPainter) -> None:
    half_step = math.tau / config.HUMAN_AIM_STEPS / 2
    for aim in (0.0, 0.05, 1.0, math.pi, -math.pi, -2.5, 3.1):
        drawn = painter.aim_step(aim) * math.tau / config.HUMAN_AIM_STEPS
        error = (drawn - aim + math.pi) % math.tau - math.pi
        assert abs(error) <= half_step + 1e-9


def test_gun_points_at_the_aim(painter: PlayerPainter) -> None:
    """The gun (light metal) is drawn toward the aim: bright pixels in front, not behind."""
    for aim in (0.0, math.pi / 2, math.pi, -math.pi / 2):
        sprite = painter.body("BLUE", "ghost", painter.aim_step(aim))
        c = sprite.get_width() / 2
        ahead = (round(c + math.cos(aim) * 32), round(c + math.sin(aim) * 32))
        behind = (round(c - math.cos(aim) * 32), round(c - math.sin(aim) * 32))
        assert sprite.get_at(ahead)[3] > 200            # the barrel is there
        assert sprite.get_at(behind)[3] < 50              # nothing reaches that far back


def test_each_class_and_team_looks_different(painter: PlayerPainter) -> None:
    sprites = {(t, c): pygame.image.tobytes(painter.body(t, c, 0), "RGBA") for t in config.TEAMS for c in config.CLASSES}
    assert len(set(sprites.values())) == len(sprites)
    sizes = {c: painter.body("RED", c, 0).get_bounding_rect().h for c in config.CLASSES}
    assert sizes["enforcer"] > sizes["hacker"] > sizes["ghost"]   # bulky, normal, slim


def test_hit_flash_is_a_white_silhouette(painter: PlayerPainter) -> None:
    body, flash = painter.body("RED", "enforcer", 5), painter.flash_of("RED", "enforcer", 5)
    assert flash.get_size() == body.get_size()
    c = body.get_width() // 2
    assert flash.get_at((c, c))[:3] == (255, 255, 255) and flash.get_at((c, c))[3] == body.get_at((c, c))[3]


def test_death_fades_out_and_leaves_a_marker(painter: PlayerPainter) -> None:
    screen = pygame.Surface((200, 200))
    painter.fx[9] = PlayerFx(0, False, died_at=1.0)
    p = player(id=9, alive=False, hp=0)
    screen.fill((0, 0, 0))
    painter.draw_body(screen, p, (100, 100), False, now=1.0 + config.DEATH_FADE_SECONDS / 2)
    mid_fade = sum(screen.get_at((x, 100))[0] for x in range(70, 130))
    screen.fill((0, 0, 0))
    painter.draw_body(screen, p, (100, 100), False, now=1.0 + config.DEATH_FADE_SECONDS * 2)
    after = sum(screen.get_at((x, 100))[0] for x in range(70, 130))
    assert mid_fade > after > 0                           # fading body, then just the marker ring
