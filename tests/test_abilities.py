"""M3 Q abilities: Hacker EMP and Enforcer firewall (server rules; prediction is in test_prediction.py)."""
from __future__ import annotations

import math
import random

import pytest

from common import classes, config
from common.physics import box_hits_wall, firewall_tiles
from server.game_state import INPUT_INVALID, GameState
from server.entities import Firewall, Player
from tests.test_game_rules import GAME_MAP, play, run

OPEN_FLOOR = (675.0, 275.0)       # 450 px of free floor to the right
TICK = config.TICK_INTERVAL


def match(*classes_: str) -> tuple[GameState, list[Player]]:
    """Players alternate RED, BLUE, RED...; no spawn protection; all standing on open floor."""
    game = GameState(random.Random(4), min_players=1)
    players = [game.add_player(f"P{i}", config.TEAMS[i % 2]) for i in range(len(classes_))]
    for p, c in zip(players, classes_):
        game.select_class(p.player_id, c)
    game.start_match()
    for i, p in enumerate(players):
        p.x, p.y = OPEN_FLOOR[0] + 60 * i, OPEN_FLOOR[1]
        p.protected_until = 0.0
    game.drain_outbox()
    return game, players


def press_q(game: GameState, p: Player, aim: float = 0.0, aim_dist: float = config.EMP_RANGE,
            dx: float = 0.0, dy: float = 0.0) -> str:
    p.last_input_seq = 0
    return game.apply_input(p.player_id, {"seq_in": 1, "dx": dx, "dy": dy, "aim_angle": aim, "fire": False,
                                          "interact": False, "ability": True, "aim_dist": aim_dist})


def release_q(p: Player) -> None:
    p.ability = False


def events(game: GameState, kind: str) -> list[dict]:
    return [o.data for o in game.drain_outbox() if o.msg_type == "EVENT" and o.data.get("kind") == kind]


# ---- EMP ---------------------------------------------------------------------------------------
def test_emp_lands_at_the_mouse_and_stuns_enemies_in_radius() -> None:
    game, (hacker, enemy, mate) = match("hacker", "enforcer", "hacker")    # RED, BLUE, RED
    enemy.x, enemy.y = hacker.x + 300, hacker.y
    mate.x, mate.y = hacker.x + 300, hacker.y + 30          # a teammate right next to the burst
    press_q(game, hacker, aim=0.0, aim_dist=300)
    run(game, TICK)
    release_q(hacker)
    assert len(game.emps) == 1 and hacker.ability_cooldown == classes.EMP_COOLDOWN_TICKS
    run(game, 300 / config.EMP_SPEED + 2 * TICK)
    assert game.emps == []
    burst = events(game, "emp")[0]
    assert burst["x"] == pytest.approx(hacker.x + 300) and burst["stunned"] == [enemy.name]
    assert enemy.stun_ticks > 0 and mate.stun_ticks == 0


def test_emp_misses_enemies_outside_the_radius_and_spawn_protected_ones() -> None:
    game, (hacker, far, shielded) = match("hacker", "ghost", "hacker")
    far.x = hacker.x + 300 + config.EMP_RADIUS + 5
    shielded.team = "BLUE"
    shielded.x, shielded.protected_until = hacker.x + 300, 1e9
    press_q(game, hacker, aim_dist=300)
    run(game, 1.0)
    assert far.stun_ticks == 0 and shielded.stun_ticks == 0


def test_throw_distance_is_clamped() -> None:
    game, (hacker,) = match("hacker")
    press_q(game, hacker, aim_dist=5000)
    run(game, TICK)
    e = game.emps[0]
    assert e.ticks_left * TICK * math.hypot(e.vx, e.vy) <= config.EMP_RANGE + 1


def test_emp_bursts_at_a_firewall() -> None:
    game, (hacker, enforcer) = match("hacker", "enforcer")
    tiles = ((15, 4), (15, 5), (15, 6))                    # a firewall at x 750-800, across the throw
    game.firewalls.append(Firewall(99, enforcer.player_id, "BLUE", tiles, game.tick + 100))
    enforcer.x, enforcer.y = hacker.x + 300, hacker.y + 200   # out of the way
    press_q(game, hacker, aim=0.0, aim_dist=config.EMP_RANGE)
    run(game, 1.0)
    burst = events(game, "emp")[0]
    assert 750 <= burst["x"] < 760                         # stopped at the wall's near edge


def test_stunned_player_cannot_move_shoot_use_q_or_download() -> None:
    game, (hacker, ghost) = match("hacker", "ghost")
    ghost.stun_ticks = classes.EMP_STUN_TICKS
    x = ghost.x
    everything = {"dx": 1.0, "fire": True, "interact": True, "ability": True}
    play(game, [(ghost, everything)], (classes.EMP_STUN_TICKS - 1) * TICK)
    assert ghost.x == x and game.bullets == [] and ghost.dash_ticks == 0
    play(game, [(ghost, everything)], 2 * TICK)            # stun over: moves (and dashes) again
    assert ghost.x > x and ghost.stun_ticks == 0


def test_emp_cancels_an_enemy_download() -> None:
    game, (hacker, raider) = match("hacker", "enforcer")
    raider.team = "BLUE"
    raider.x, raider.y = GAME_MAP.terminal("RED")
    raider.interact = True
    run(game, 0.5)
    assert raider.download is not None
    hacker.x, hacker.y = raider.x - 100, raider.y
    press_q(game, hacker, aim=0.0, aim_dist=100)
    run(game, 0.5)
    cancels = [o.data for o in game.drain_outbox() if o.data.get("kind") == "download_cancel"]
    assert raider.download is None and cancels[-1]["reason"] == "emp"


def test_holding_q_throws_only_once_per_cooldown() -> None:
    game, (hacker,) = match("hacker")
    hold_q = [(hacker, {"ability": True, "aim_dist": 100.0})]
    play(game, hold_q, config.EMP_COOLDOWN - 0.5)
    assert len(events(game, "emp")) == 1
    play(game, hold_q, 1.0)                                # cooldown over, Q still held: throws again
    assert len(game.emps) + len(events(game, "emp")) == 1


def test_aim_dist_is_validated() -> None:
    game, (hacker,) = match("hacker")
    for bad in (-1.0, float("nan"), "far", True):
        data = {"seq_in": 9, "dx": 0, "dy": 0, "aim_angle": 0, "fire": False, "interact": False,
                "ability": True, "aim_dist": bad}
        assert game.apply_input(hacker.player_id, data) == INPUT_INVALID


# ---- firewall -----------------------------------------------------------------------------------
def test_firewall_tiles_across_the_facing() -> None:
    x, y = OPEN_FLOOR
    assert firewall_tiles(GAME_MAP, x, y, 0.0) == [(15, 4), (15, 5), (15, 6)]            # facing right
    assert firewall_tiles(GAME_MAP, x, y, -math.pi / 2) == [(12, 3), (13, 3), (14, 3)]   # facing up
    assert firewall_tiles(GAME_MAP, x, y, 0.3) == firewall_tiles(GAME_MAP, x, y, 0.0)    # rounded


def test_firewall_blocks_movement_and_bullets_then_expires() -> None:
    game, (enforcer, shooter) = match("enforcer", "hacker")
    shooter.x, shooter.y = enforcer.x + 300, enforcer.y + 0   # BLUE, on the far side, same row
    press_q(game, enforcer, aim=0.0)
    run(game, TICK)
    release_q(enforcer)
    assert len(game.firewalls) == 1 and enforcer.ability_cooldown == classes.FIREWALL_COOLDOWN_TICKS
    assert events(game, "firewall")[0]["tiles"] == [[15, 4], [15, 5], [15, 6]]
    hp = enforcer.hp
    both = [(shooter, {"aim_angle": math.pi, "fire": True}), (enforcer, {"dx": 1.0})]
    play(game, both, 2.0)
    assert enforcer.hp == hp                               # every bullet hit the firewall
    assert enforcer.x + config.PLAYER_RADIUS <= 750        # walked into it and stopped
    play(game, both, config.FIREWALL_SECONDS)
    assert game.firewalls == [] and enforcer.x > 800       # gone: walks through


def test_firewall_lasts_exactly_its_ticks() -> None:
    game, (enforcer,) = match("enforcer")
    press_q(game, enforcer)
    run(game, TICK)
    placed_at = game.tick
    wall = game.firewalls[0]
    assert wall.until_tick == placed_at + 1 + classes.FIREWALL_TICKS
    blocking = 0
    for _ in range(classes.FIREWALL_TICKS + 5):
        run(game, TICK)
        if game.firewalls and game.tick < wall.until_tick:     # the rule: blocks on tick t < until_tick
            blocking += 1
    assert blocking == classes.FIREWALL_TICKS and game.firewalls == []


@pytest.mark.parametrize("problem", ["wall", "player", "firewall"])
def test_firewall_is_refused_with_one_notice_and_no_cooldown(problem: str) -> None:
    game, (enforcer, other) = match("enforcer", "hacker")
    other.x, other.y = 1500, 1000
    if problem == "wall":
        enforcer.x, enforcer.y = 75.0, 475.0                    # RED base, facing the west map edge
        aim = math.pi
    else:
        aim = 0.0
        if problem == "player":
            other.x, other.y = 775.0, 275.0                     # standing where the wall would go
        else:
            game.firewalls.append(Firewall(50, other.player_id, "BLUE", ((15, 6), (15, 7), (15, 8)), 10_000))
    press_q(game, enforcer, aim=aim)
    run(game, 1.0)                                              # Q held for a second
    notices = [o.data["text"] for o in game.drain_outbox() if o.data.get("kind") == "notice"]
    assert len(notices) == 1 and notices[0].startswith("Can't place a firewall")
    assert enforcer.ability_cooldown == 0 and len(game.firewalls) == (1 if problem == "firewall" else 0)


def test_nobody_respawns_inside_a_firewall() -> None:
    game, (enforcer,) = match("enforcer")
    spawns = GAME_MAP.spawn_points("RED")
    tiles = {(int(x // config.TILE_SIZE), int(y // config.TILE_SIZE)) for x, y in spawns[:-1]}
    game.firewalls.append(Firewall(7, enforcer.player_id, "RED", tuple(tiles), 10_000))
    blocked = frozenset(tiles)
    for _ in range(20):
        x, y = game.spawn_point("RED")
        assert not box_hits_wall(GAME_MAP, x, y, config.PLAYER_RADIUS, blocked)


def test_state_lists_emps_and_walls() -> None:
    game, (hacker, enforcer) = match("hacker", "enforcer")
    press_q(game, hacker, aim_dist=400)
    press_q(game, enforcer, aim=0.0)
    run(game, TICK)
    snap = game.snapshot()
    assert snap["emps"][0].keys() == {"id", "x", "y", "team"}
    assert snap["walls"][0].keys() == {"id", "team", "tiles", "until_tick"}
    assert {"stun", "ability_cd", "dash"} <= snap["players"][0].keys()
