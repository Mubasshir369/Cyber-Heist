"""M3 base turrets: slow, dodgeable shots at intruders; hold E for 2 s to switch one off for 10 s."""
from __future__ import annotations

import math
import random

import pytest

from common import classes, config
from common.physics import box_hits_wall
from server.entities import Firewall
from server.game_state import GameState
from tests.test_game_rules import GAME_MAP, play, run

TICK = config.TICK_INTERVAL


def match() -> tuple[GameState, object, object]:
    """A RED raider and a BLUE defender; the defender stays home far from the action."""
    game = GameState(random.Random(8))
    raider, defender = game.add_player("Raider", "RED"), game.add_player("Defender", "BLUE")
    game.start_match()
    raider.protected_until = defender.protected_until = 0.0
    defender.x, defender.y = 1200, 125
    game.drain_outbox()
    return game, raider, defender


def blue_turret(game: GameState):
    return game.turrets["BLUE"]


def turret_shots(game: GameState) -> list:
    return [b for b in game.bullets if b.kind == "turret"]


def events(game: GameState, kind: str) -> list[dict]:
    return [o.data for o in game.drain_outbox() if o.msg_type == "EVENT" and o.data.get("kind") == kind]


def test_one_turret_per_base_next_to_the_terminal() -> None:
    game, *_ = match()
    assert set(game.turrets) == set(config.TEAMS)
    for team, t in game.turrets.items():
        tx, ty = GAME_MAP.terminal(team)
        assert math.hypot(t.x - tx, t.y - ty) == pytest.approx(config.TURRET_DISTANCE)
        assert GAME_MAP.in_base(team, t.x, t.y) and not GAME_MAP.is_solid_at(t.x, t.y)
        assert math.hypot(t.x - tx, t.y - ty) > config.TURRET_HACK_RADIUS + config.TERMINAL_RADIUS   # no overlap


def test_shoots_an_intruder_who_stands_still() -> None:
    game, raider, _ = match()
    t = blue_turret(game)
    raider.x, raider.y = t.x, t.y - 200
    assert not box_hits_wall(GAME_MAP, raider.x, raider.y, config.PLAYER_RADIUS)
    run(game, 1.0)
    assert raider.hp == classes.max_hp(raider.player_class) - config.TURRET_DAMAGE
    shot = turret_shots(game)[0] if turret_shots(game) else None
    assert shot is None or math.hypot(shot.vx, shot.vy) == pytest.approx(config.TURRET_BULLET_SPEED)


def test_a_sidestep_dodges_the_slow_shot() -> None:
    game, raider, _ = match()
    t = blue_turret(game)
    raider.x, raider.y = t.x, t.y - 200
    game.step(TICK)                                         # the turret fires at where the raider stands
    assert len(turret_shots(game)) == 1
    play(game, [(raider, {"dx": 1.0})], 0.8)                # run sideways
    assert raider.hp == classes.max_hp(raider.player_class)


def test_ignores_teammates_protected_players_and_enemies_outside_its_base() -> None:
    game, raider, defender = match()
    t = blue_turret(game)
    defender.x, defender.y = t.x, t.y - 200                  # its own team
    raider.x, raider.y = t.x + 300, t.y                      # in range, but outside the BLUE base
    assert not GAME_MAP.in_base("BLUE", raider.x, raider.y)
    run(game, 2.0)
    assert turret_shots(game) == [] and raider.hp == classes.max_hp(raider.player_class)
    raider.x, raider.y = t.x, t.y - 200
    raider.protected_until = game.clock + 5.0                # just respawned somewhere? still protected
    run(game, 2.0)
    assert turret_shots(game) == []


def test_firewalls_block_its_line_of_sight() -> None:
    game, raider, _ = match()
    t = blue_turret(game)
    raider.x, raider.y = t.x, t.y - 200
    tile = GAME_MAP.tile
    wall = ((int(t.x // tile), int((t.y - 100) // tile)),)
    game.firewalls.append(Firewall(1, 0, "RED", wall, until_tick=game.tick + 100))
    run(game, 2.0)
    assert turret_shots(game) == [] and raider.hp == classes.max_hp(raider.player_class)


def test_hold_e_for_two_seconds_disables_it_for_ten() -> None:
    game, raider, _ = match()
    t = blue_turret(game)
    raider.x, raider.y = t.x - 40, t.y                       # inside the hack circle (and its blind spot)
    play(game, [(raider, {"interact": True})], config.TURRET_HACK_SECONDS - 0.5)
    assert raider.hack is not None and not t.offline
    assert 0 < raider.to_dict(game.clock)["hack"] < 1
    play(game, [(raider, {"interact": True})], 0.6)
    assert t.offline and raider.hack is None
    (hacked,) = events(game, "turret_hacked")
    assert (hacked["team"], hacked["by"], hacked["seconds"]) == ("BLUE", "Raider", config.TURRET_DISABLE_SECONDS)
    assert game.snapshot()["turrets"][1]["disabled_for"] > 9
    raider.x, raider.y = t.x, t.y - 200                      # stand in the open: it doesn't fire while off
    run(game, config.TURRET_DISABLE_SECONDS - 1.0)
    assert turret_shots(game) == [] and raider.hp == classes.max_hp(raider.player_class)
    run(game, 2.0)
    assert events(game, "turret_online") == [{"kind": "turret_online", "team": "BLUE"}]
    assert raider.hp < classes.max_hp(raider.player_class)  # back online, shooting again


def test_hack_resets_on_release_damage_and_stun() -> None:
    game, raider, defender = match()
    t = blue_turret(game)
    raider.x, raider.y = t.x - 40, t.y
    hold = [(raider, {"interact": True})]
    play(game, hold, 1.0)
    play(game, [(raider, {})], TICK)                         # let go of E
    assert raider.hack is None
    play(game, hold, 1.0)
    game.damage(raider, 10, defender.player_id)              # shot by a defender
    assert raider.hack is None
    play(game, hold, 1.0)
    raider.stun_ticks = 5                                    # EMP
    play(game, hold, TICK)
    assert raider.hack is None and not t.offline


def test_own_turret_cannot_be_hacked() -> None:
    game, _, defender = match()
    t = blue_turret(game)
    defender.x, defender.y = t.x - 40, t.y
    play(game, [(defender, {"interact": True})], config.TURRET_HACK_SECONDS + 0.5)
    assert defender.hack is None and not t.offline


def test_turret_kill_is_reported_with_its_team() -> None:
    game, raider, _ = match()
    t = blue_turret(game)
    raider.x, raider.y = t.x, t.y - 200
    raider.hp = config.TURRET_DAMAGE
    run(game, 1.5)
    (kill,) = events(game, "kill")
    assert kill["turret"] == "BLUE" and kill["killer_id"] is None and not raider.alive
