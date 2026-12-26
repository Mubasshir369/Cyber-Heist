"""Client polish: sounds never crash, minimap, damage numbers and screen shake. Headless pygame."""
from __future__ import annotations

import os
import random
import time
from pathlib import Path

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import pygame  # noqa: E402
import pytest  # noqa: E402

from client.renderer import WorldRenderer  # noqa: E402
from client.sound import SoundBank  # noqa: E402
from common import config  # noqa: E402
from common.map_data import load_map  # noqa: E402
from server.game_state import GameState  # noqa: E402


@pytest.fixture(scope="module")
def screen() -> pygame.Surface:
    pygame.init()
    yield pygame.display.set_mode((config.SCREEN_WIDTH, config.SCREEN_HEIGHT))
    pygame.quit()


def duel_state() -> tuple[GameState, dict]:
    game = GameState(random.Random(5))
    game.add_player("Me", "RED")
    game.add_player("Other", "BLUE")
    game.start_match()
    return game, game.snapshot()


def test_missing_sound_folder_is_silent(screen: pygame.Surface, tmp_path: Path) -> None:
    bank = SoundBank(tmp_path / "nothing_here")
    assert bank.sounds == {}
    bank.play("shoot")            # no file: no crash
    bank.play("no_such_sound")
    assert bank.toggle_mute() is True
    assert bank.toggle_mute() is False


def test_generated_sounds_load(screen: pygame.Surface) -> None:
    bank = SoundBank()
    if not pygame.mixer.get_init():
        pytest.skip("no audio device")
    if not bank.sounds:
        pytest.skip("run python -m tools.make_sounds first")
    bank.play("hit")


def test_minimap_is_drawn_top_right(screen: pygame.Surface) -> None:
    _, state = duel_state()
    renderer = WorldRenderer(load_map(config.MAP_NAME))
    screen.fill((0, 0, 0))
    renderer.draw(screen, (0.0, 0.0), state, 1)
    rect = renderer.minimap.rect
    assert rect.right == config.SCREEN_WIDTH - config.MINIMAP_MARGIN
    assert rect.bottom + 6 <= config.KILL_FEED_TOP   # the kill feed starts below it


def test_my_hp_drop_gives_damage_number_and_shake(screen: pygame.Surface) -> None:
    game, state = duel_state()
    renderer = WorldRenderer(load_map(config.MAP_NAME))
    renderer.draw(screen, (0.0, 0.0), state, 1)
    game.players[1].hp -= 20
    renderer.draw(screen, (0.0, 0.0), game.snapshot(), 1)
    assert [(p["id"], amount) for p, amount in renderer.last_hits] == [(1, 20)]
    assert renderer.floaters and renderer.floaters[0][2] == "-20"
    assert renderer.shake_until > time.monotonic()


def test_enemy_hit_gives_number_but_no_shake(screen: pygame.Surface) -> None:
    game, state = duel_state()
    renderer = WorldRenderer(load_map(config.MAP_NAME))
    renderer.draw(screen, (0.0, 0.0), state, 1)
    game.players[2].hp -= 20
    renderer.draw(screen, (0.0, 0.0), game.snapshot(), 1)
    assert len(renderer.floaters) == 1
    assert renderer.shake_until == 0.0


def test_shake_fades_and_stays_small() -> None:
    pygame.init()
    renderer = WorldRenderer(load_map(config.MAP_NAME))
    now = time.monotonic()
    assert renderer._shaken((100.0, 50.0), now) == (100.0, 50.0)
    renderer.shake_until = now + config.SHAKE_SECONDS
    x, y = renderer._shaken((100.0, 50.0), now)
    assert abs(x - 100.0) <= config.SHAKE_PIXELS and abs(y - 50.0) <= config.SHAKE_PIXELS
    assert renderer._shaken((100.0, 50.0), now + config.SHAKE_SECONDS) == (100.0, 50.0)
