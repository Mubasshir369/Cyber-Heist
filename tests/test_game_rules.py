"""Game rule tests (pure logic, no sockets): map, collision, combat, cores, match flow."""
from __future__ import annotations

import math
import random

import pytest

from common import classes, config
from common.map_data import BASE_CHARS, load_map
from server.entities import CORE_CAPTURED, CORE_CARRIED, CORE_DROPPED, CORE_VAULT, Core, Player
from server.game_state import (DRAW, PHASE_LOBBY, PHASE_MATCH, PHASE_RESULTS, GameState, clean_chat_text,
                               decide_winner, pick_mvp)
from common.physics import box_hits_wall, move_with_collision, segment_circle_t, segment_wall_t

DL = classes.download_seconds(config.DEFAULT_CLASS)   # download time of a new player
GAME_MAP = load_map(config.MAP_NAME)
T = config.TILE_SIZE
R = config.PLAYER_RADIUS
EPS = config.COLLISION_EPSILON


# ---- step 1: map and collision ----------------------------------------------------
def test_map_matches_world_size_and_is_mirror_fair() -> None:
    assert (GAME_MAP.width, GAME_MAP.height) == (config.WORLD_WIDTH, config.WORLD_HEIGHT)
    swap = {"R": "B", "B": "R", "r": "b", "b": "r"}
    for r in range(GAME_MAP.row_count):
        for c in range(GAME_MAP.cols):
            left = GAME_MAP.char_at_tile(c, r)
            right = GAME_MAP.char_at_tile(GAME_MAP.cols - 1 - c, r)
            assert swap.get(left, left) == right


def test_bases_terminals_and_spawns() -> None:
    for team in config.TEAMS:
        tx, ty = GAME_MAP.terminal(team)
        assert GAME_MAP.in_base(team, tx, ty)
        spawns = GAME_MAP.spawn_points(team)
        assert spawns
        assert all(not box_hits_wall(GAME_MAP, x, y, R) for x, y in spawns)
        assert all(GAME_MAP.char_at_tile(*GAME_MAP.tile_of(x, y)) in BASE_CHARS[team] for x, y in spawns)
    assert GAME_MAP.terminal("RED")[0] < GAME_MAP.width / 2 < GAME_MAP.terminal("BLUE")[0]


def test_outside_the_map_is_solid() -> None:
    assert GAME_MAP.is_solid_at(-1, 100)
    assert GAME_MAP.is_solid_at(100, GAME_MAP.height + 1)
    assert GAME_MAP.is_solid_tile(GAME_MAP.cols, 0)


def test_move_stops_flush_against_wall() -> None:
    # tile (9, 1) is a wall; start in the open tile (8, 1) and walk right
    assert GAME_MAP.is_solid_tile(9, 1) and not GAME_MAP.is_solid_tile(8, 1)
    x, y = 8 * T + T / 2, 1 * T + T / 2
    for _ in range(20):
        x, y = move_with_collision(GAME_MAP, x, y, 13, 0)
    assert x == pytest.approx(9 * T - R - EPS)
    assert not box_hits_wall(GAME_MAP, x, y, R)


def test_player_slides_along_wall() -> None:
    x, y = 8 * T + T / 2, 1 * T + T / 2 + 5
    for _ in range(5):
        x, y = move_with_collision(GAME_MAP, x, y, 13, 13)
    assert x == pytest.approx(9 * T - R - EPS)   # blocked on X
    assert y > 1 * T + T / 2 + 5 + 40           # still moved on Y


def test_cannot_leave_the_map() -> None:
    x, y = GAME_MAP.spawn_points("RED")[0]
    for _ in range(300):
        x, y = move_with_collision(GAME_MAP, x, y, -13, 0)
    assert x == pytest.approx(T + R + EPS)  # column 0 is the border wall


def test_random_walk_never_enters_a_wall() -> None:
    rng = random.Random(7)
    x, y = GAME_MAP.spawn_points("BLUE")[3]
    for _ in range(5000):
        step = config.PLAYER_SPEED * config.TICK_INTERVAL
        x, y = move_with_collision(GAME_MAP, x, y, rng.uniform(-1, 1) * step, rng.uniform(-1, 1) * step)
        assert not box_hits_wall(GAME_MAP, x, y, R)


# ---- step 2: bullets, hits, cooldown, HP, death, respawn -----------------------------
def make_duel(shooter_pos: tuple[float, float], target_pos: tuple[float, float]):
    """A RED shooter and a BLUE target at given positions, spawn protection removed."""
    game = GameState(random.Random(1))
    shooter, target = game.add_player("Shooter", "RED"), game.add_player("Target", "BLUE")
    assert (shooter.team, target.team) == ("RED", "BLUE")
    game.start_match()
    game.turrets.clear()   # M2 combat rules, without base turrets (those are in test_turrets.py)
    (shooter.x, shooter.y), (target.x, target.y) = shooter_pos, target_pos
    shooter.protected_until = target.protected_until = 0.0
    return game, shooter, target


def aim_at(src, dst) -> float:
    return math.atan2(dst.y - src.y, dst.x - src.x)


def run(game: GameState, seconds: float) -> None:
    """Step the game without new INPUTs: nobody moves, held fire/E keep their state."""
    for _ in range(round(seconds / config.TICK_INTERVAL)):
        game.step(config.TICK_INTERVAL)


def play(game: GameState, inputs: list[tuple[Player, dict]], seconds: float) -> None:
    """Step the game while each player sends one INPUT per tick (like a real client)."""
    for _ in range(round(seconds / config.TICK_INTERVAL)):
        for p, data in inputs:
            game.apply_input(p.player_id, {"dx": 0.0, "dy": 0.0, "aim_angle": 0.0, "fire": False,
                                           "interact": False, **data, "seq_in": p.last_input_seq + 1})
        game.step(config.TICK_INTERVAL)


def test_segment_circle_hit_miss_and_tunnelling() -> None:
    assert segment_circle_t(0, 0, 100, 0, 50, 0, 10) == pytest.approx(0.4)   # enters at x=40
    assert segment_circle_t(0, 0, 100, 0, 50, 30, 10) is None                # passes above
    assert segment_circle_t(0, 0, 100, 0, 0, 0, 10) == 0.0                   # starts inside
    assert segment_circle_t(0, 0, 30, 0, 50, 0, 10) is None                  # stops short
    # both end points are outside the circle, but the path crosses it: still a hit
    assert segment_circle_t(0, 0, 100, 0, 50, 5, 10) is not None


def test_segment_wall_detects_thin_crossing() -> None:
    y = 1 * T + T / 2            # row 1, wall tile at column 9 (x 450..500)
    t = segment_wall_t(GAME_MAP, 425, y, 525, y)
    assert t is not None and 425 + 100 * t >= 450
    assert segment_wall_t(GAME_MAP, 425, y, 445, y) is None


def test_fire_cooldown_is_enforced_by_server() -> None:
    game, shooter, _ = make_duel((550, 125), (2000, 125))
    shooter.fire = True
    shooter.aim = math.pi / 2  # into the open, nobody there
    fired_ids = set()
    for _ in range(round(2.0 / config.TICK_INTERVAL)):
        game.step(config.TICK_INTERVAL)
        fired_ids.update(b.bullet_id for b in game.bullets)
    assert len(fired_ids) <= 2.0 / config.FIRE_COOLDOWN + 1
    assert len(fired_ids) >= 2.0 / config.FIRE_COOLDOWN - 1


def test_hits_kill_then_respawn_in_own_base() -> None:
    game, shooter, target = make_duel((550, 125), (850, 125))
    shooter.aim, shooter.fire = aim_at(shooter, target), True
    hits_to_kill = math.ceil(config.PLAYER_MAX_HP / config.BULLET_DAMAGE)
    run(game, hits_to_kill * config.FIRE_COOLDOWN + 0.6)
    assert not target.alive and target.hp == 0
    assert (shooter.kills, target.deaths) == (1, 1)
    kills = [o.data for o in game.drain_outbox() if o.data.get("kind") == "kill"]
    assert kills == [{"kind": "kill", "killer_id": shooter.player_id, "killer": "Shooter",
                      "victim_id": target.player_id, "victim": "Target", "team": "RED", "turret": None}]
    shooter.fire = False
    run(game, config.RESPAWN_SECONDS + 0.1)
    assert target.alive and target.hp == config.PLAYER_MAX_HP
    assert GAME_MAP.in_base("BLUE", target.x, target.y)
    assert game.clock < target.protected_until  # spawn protection after respawn


def test_walls_block_bullets() -> None:
    y = 1 * T + T / 2  # wall tile (9, 1) between the two players
    game, shooter, target = make_duel((425, y), (525, y))
    shooter.aim, shooter.fire = 0.0, True
    run(game, 1.0)
    assert target.hp == config.PLAYER_MAX_HP


def test_no_friendly_fire_and_spawn_protection() -> None:
    game, shooter, target = make_duel((550, 125), (850, 125))
    mate = game.add_player("Mate", "RED")               # a RED team-mate
    mate.x, mate.y, mate.protected_until = 700, 125, 0.0  # stands in the line of fire
    target.protected_until = game.clock + 100            # target is protected
    shooter.aim, shooter.fire = 0.0, True
    run(game, 1.0)
    assert mate.hp == config.PLAYER_MAX_HP
    assert target.hp == config.PLAYER_MAX_HP


def test_dead_players_do_not_move_or_shoot() -> None:
    game, shooter, target = make_duel((550, 125), (850, 125))
    game.damage(shooter, config.PLAYER_MAX_HP, target.player_id)
    assert not shooter.alive
    game.apply_input(shooter.player_id, {"seq_in": 1, "dx": 1, "dy": 0, "aim_angle": 0, "fire": True, "interact": False})
    x_before = shooter.x
    run(game, 1.0)
    assert shooter.x == x_before and not game.bullets


# ---- step 3: downloading and carrying cores ---------------------------------------------
def make_raider() -> tuple[GameState, Player, Player]:
    """RED raider standing on the BLUE terminal, BLUE defender far away; no spawn protection."""
    game = GameState(random.Random(3))
    raider, defender = game.add_player("Raider", "RED"), game.add_player("Defender", "BLUE")
    game.start_match()
    game.turrets.clear()   # core rules without base turrets (those are in test_turrets.py)
    raider.x, raider.y = GAME_MAP.terminal("BLUE")
    defender.x, defender.y = 1200, 125
    raider.protected_until = defender.protected_until = 0.0
    return game, raider, defender


def kinds(game: GameState) -> list[str]:
    return [o.data["kind"] for o in game.drain_outbox() if o.msg_type == "EVENT"]


def test_holding_e_for_the_download_time_takes_a_core() -> None:
    game, raider, _ = make_raider()
    raider.interact = True
    run(game, DL - 0.2)
    assert raider.carrying is None and raider.download is not None
    run(game, 0.3)
    core = game.cores[raider.carrying]
    assert (core.team, core.state, core.carrier_id) == ("BLUE", CORE_CARRIED, raider.player_id)
    assert kinds(game) == ["download_start", "pickup"]
    assert sum(c.state == CORE_VAULT for c in game.cores.values() if c.team == "BLUE") == config.CORES_PER_VAULT - 1


def test_releasing_e_or_walking_away_cancels_and_resets() -> None:
    game, raider, _ = make_raider()
    raider.interact = True
    run(game, DL / 2)
    raider.interact = False
    run(game, 0.1)
    assert raider.download is None
    assert kinds(game) == ["download_start", "download_cancel"]
    raider.interact = True
    run(game, DL / 2)
    raider.x -= config.TERMINAL_RADIUS * 3  # teleport out of range (test only)
    run(game, 0.1)
    assert raider.download is None and raider.carrying is None


def test_damage_cancels_download() -> None:
    game, raider, defender = make_raider()
    raider.interact = True
    run(game, DL * 0.75)
    game.damage(raider, config.BULLET_DAMAGE, defender.player_id)
    cancels = [o.data for o in game.drain_outbox() if o.data.get("kind") == "download_cancel"]
    assert cancels[-1]["reason"] == "damage"
    run(game, 0.1)  # still holding E: a new download starts from zero
    assert raider.download is not None and raider.download < 0.5


def test_cannot_download_own_vault_or_an_empty_vault() -> None:
    game, raider, defender = make_raider()
    defender.x, defender.y = GAME_MAP.terminal("BLUE")  # BLUE on its own terminal
    defender.interact = True
    run(game, DL + 0.5)
    assert defender.carrying is None and defender.download is None
    for core in game.cores.values():
        if core.team == "BLUE":
            core.state, core.respawn_at = CORE_CAPTURED, 1e9   # empty the BLUE vault (test only)
    raider.interact = True
    run(game, DL + 0.5)
    assert raider.carrying is None


def test_carrier_is_slower() -> None:
    game, raider, defender = make_raider()
    raider.interact = True
    run(game, DL + 0.1)
    assert raider.carrying is not None
    raider.interact = False
    for p in (raider, defender):
        p.x, p.y = 550, 125 if p is raider else 75
    play(game, [(raider, {"dx": 1.0}), (defender, {"dx": 1.0})], 1.0)
    assert raider.x - 550 == pytest.approx((defender.x - 550) * config.CARRIER_SPEED_MULT, rel=0.01)
    core = game.cores[raider.carrying]
    assert (core.x, core.y) == (raider.x, raider.y)  # the core moves with its carrier


# ---- step 4: drop, pickup, return, auto-return, capture, core respawn ----------------
def carrying_raider() -> tuple[GameState, Player, Player, Core]:
    """A RED raider that has just downloaded a BLUE core (out of the BLUE base)."""
    game, raider, defender = make_raider()
    raider.interact = True
    run(game, DL + 0.1)
    raider.interact = False
    raider.x, raider.y = 1200, 125     # open floor in mid-map (test teleport)
    defender.x, defender.y = 1500, 1275  # far away, so it doesn't touch the core by accident
    run(game, 0.05)
    game.drain_outbox()
    return game, raider, defender, game.cores[raider.carrying]


def test_carrier_death_drops_the_core_where_they_died() -> None:
    game, raider, defender, core = carrying_raider()
    game.damage(raider, config.PLAYER_MAX_HP, defender.player_id)
    assert raider.carrying is None
    assert (core.state, core.carrier_id, core.x, core.y) == (CORE_DROPPED, None, raider.x, raider.y)
    assert "drop" in kinds(game)


def test_attacker_picks_up_a_dropped_core() -> None:
    game, raider, defender, core = carrying_raider()
    game.damage(raider, config.PLAYER_MAX_HP, defender.player_id)
    mate = game.add_player("Mate", "RED")
    mate.x, mate.y = core.x + 10, core.y
    run(game, 0.05)
    assert (core.state, core.carrier_id, mate.carrying) == (CORE_CARRIED, mate.player_id, core.core_id)


def test_owner_team_returns_a_dropped_core_by_touch() -> None:
    game, raider, defender, core = carrying_raider()
    game.damage(raider, config.PLAYER_MAX_HP, defender.player_id)
    game.drain_outbox()
    defender.x, defender.y = core.x, core.y + 10
    run(game, 0.05)
    assert core.state == CORE_VAULT and (core.x, core.y) == GAME_MAP.terminal("BLUE")
    assert defender.returns == 1
    returns = [o.data for o in game.drain_outbox() if o.data.get("kind") == "return"]
    assert returns[0]["by"] == "Defender"


def test_dropped_core_auto_returns_after_timeout() -> None:
    game, raider, defender, core = carrying_raider()
    game.damage(raider, config.PLAYER_MAX_HP, defender.player_id)
    run(game, config.CORE_AUTO_RETURN - 0.5)
    assert core.state == CORE_DROPPED
    run(game, 0.6)
    assert core.state == CORE_VAULT and core.carrier_id is None


def test_delivering_to_own_base_scores_and_core_respawns() -> None:
    game, raider, _, core = carrying_raider()
    raider.x, raider.y = GAME_MAP.spawn_points("RED")[0]   # step into the RED base
    run(game, 0.05)
    assert game.score == {"RED": 1, "BLUE": 0}
    assert (raider.captures, raider.carrying, core.state) == (1, None, CORE_CAPTURED)
    captures = [o.data for o in game.drain_outbox() if o.data.get("kind") == "capture"]
    assert captures[0]["score"] == {"RED": 1, "BLUE": 0}
    assert game.snapshot()["score"] == {"RED": 1, "BLUE": 0}
    run(game, config.CORE_RESPAWN_SECONDS - 0.2)
    assert core.state == CORE_CAPTURED
    run(game, 0.3)
    assert core.state == CORE_VAULT
    assert "core_respawn" in kinds(game)


def test_carrier_leaving_drops_the_core() -> None:
    game, raider, _, core = carrying_raider()
    game.remove_player(raider.player_id)
    assert core.state == CORE_DROPPED and core.carrier_id is None


def test_carrier_cannot_pick_up_a_second_core() -> None:
    game, raider, defender, core = carrying_raider()
    other = next(c for c in game.cores.values() if c.team == "BLUE" and c.state == CORE_VAULT)
    other.state, other.x, other.y, other.dropped_at = CORE_DROPPED, raider.x + 5, raider.y, game.clock
    run(game, 0.05)
    assert other.state == CORE_DROPPED and raider.carrying == core.core_id


# ---- step 5: lobby, timer, results, winner, MVP ----------------------------------------
def make_lobby(n: int = 2, match_seconds: float = 30.0) -> tuple[GameState, list[Player]]:
    game = GameState(random.Random(5), match_seconds=match_seconds, min_players=2)
    players = [game.add_player(f"P{i}", config.TEAMS[i % 2]) for i in range(n)]   # RED, BLUE, RED...
    return game, players


def types(game: GameState) -> list[str]:
    return [o.msg_type for o in game.drain_outbox()]


def test_countdown_starts_when_all_ready_and_cancels_on_unready() -> None:
    game, (a, b) = make_lobby()
    game.set_ready(a.player_id, True)
    assert game.countdown_end is None            # b is not ready yet
    game.set_ready(b.player_id, True)
    assert game.countdown_end == pytest.approx(game.clock + config.LOBBY_COUNTDOWN)
    run(game, 2.0)
    game.set_ready(b.player_id, False)           # changed their mind
    assert game.countdown_end is None
    run(game, config.LOBBY_COUNTDOWN + 1)
    assert game.phase == PHASE_LOBBY


def test_match_needs_min_players_and_both_teams() -> None:
    game, (a,) = make_lobby(1)
    game.set_ready(a.player_id, True)
    assert not game.can_start()                   # alone
    b = game.add_player("B", "BLUE")
    game.set_ready(b.player_id, True)
    assert game.can_start()
    game.select_team(b.player_id, "RED")          # 2-0 would break balance: refused
    assert b.team == "BLUE"
    notices = [o for o in game.drain_outbox() if o.data.get("kind") == "notice"]
    assert notices and notices[-1].to_player == b.player_id


def test_team_select_allowed_when_balanced() -> None:
    game, (a, b, c) = make_lobby(3)               # RED, BLUE, RED
    game.select_team(c.player_id, "BLUE")         # 2-1 -> 1-2 is fine
    assert c.team == "BLUE"
    assert GAME_MAP.in_base("BLUE", c.x, c.y)     # moved to the new base
    game.select_team(a.player_id, "BLUE")         # 1-2 -> 0-3 is not
    assert a.team == "RED"


def test_full_cycle_lobby_match_results_lobby() -> None:
    game, (a, b) = make_lobby(match_seconds=30.0)
    for p in (a, b):
        game.set_ready(p.player_id, True)
    game.drain_outbox()
    run(game, config.LOBBY_COUNTDOWN + 0.1)
    assert game.phase == PHASE_MATCH
    assert "MATCH_START" in types(game)
    assert game.time_left() == pytest.approx(30.0 - 0.1, abs=0.06)
    run(game, 29.0)
    assert game.phase == PHASE_MATCH and 0 < game.time_left() < 1.0
    run(game, 1.0)                                # 0-0 at 0:00: overtime, then the cap ends it as a DRAW
    assert game.phase == PHASE_MATCH and game.overtime
    run(game, config.OVERTIME_SECONDS)
    assert game.phase == PHASE_RESULTS
    end = [o.data for o in game.drain_outbox() if o.msg_type == "MATCH_END"][0]
    assert end["winner"] == "DRAW" and end["score"] == {"RED": 0, "BLUE": 0}
    assert end["reason"] == "overtime_draw"
    assert {row["name"] for row in end["players"]} == {"P0", "P1"}
    run(game, config.RESULTS_SECONDS + 0.1)
    assert game.phase == PHASE_LOBBY
    assert not a.ready and not b.ready            # must READY again


def test_match_start_resets_score_stats_and_cores() -> None:
    game, (a, b) = make_lobby()
    game.start_match()
    a.kills, b.deaths, game.score["RED"] = 3, 3, 2
    game.cores[1].state = CORE_CAPTURED
    game.end_match()
    game.start_match()
    assert (a.kills, b.deaths, game.score["RED"]) == (0, 0, 0)
    assert all(c.state == CORE_VAULT for c in game.cores.values())
    assert all(GAME_MAP.in_base(p.team, p.x, p.y) for p in (a, b))


def test_decide_winner() -> None:
    assert decide_winner({"RED": 2, "BLUE": 1}) == "RED"
    assert decide_winner({"RED": 0, "BLUE": 3}) == "BLUE"
    assert decide_winner({"RED": 1, "BLUE": 1}) == DRAW


def test_mvp_prefers_objective_then_fewer_deaths() -> None:
    game, (a, b, c) = make_lobby(3)
    assert pick_mvp([a, b, c]) is None            # nobody did anything
    a.kills = 5                                    # 50 points
    b.captures = 1                                 # 100 points
    assert pick_mvp([a, b, c]) is b
    c.captures, c.deaths, b.deaths = 1, 0, 2       # tie on points: fewer deaths wins
    assert pick_mvp([a, b, c]) is c


def test_late_joiner_gets_match_start_and_empty_match_returns_to_lobby() -> None:
    game, (a, b) = make_lobby()
    game.start_match()
    game.drain_outbox()
    late = game.add_player("Late")
    out = game.drain_outbox()
    assert [(o.msg_type, o.to_player) for o in out] == [("MATCH_START", late.player_id)]
    for p in (a, b, late):
        game.remove_player(p.player_id)
    assert game.phase == PHASE_LOBBY


# ---- step 6: team chat --------------------------------------------------------------
def test_chat_text_is_cleaned_and_limited() -> None:
    assert clean_chat_text("  hello team  ") == "hello team"
    assert clean_chat_text("bad\x00\x07 bytes\n") == "bad bytes"
    assert clean_chat_text("x" * config.CHAT_MAX_LEN) is not None
    assert clean_chat_text("x" * (config.CHAT_MAX_LEN + 1)) is None
    assert clean_chat_text("   ") is None
    assert clean_chat_text(42) is None


def test_chat_goes_to_the_senders_team_only() -> None:
    game, (red, blue) = make_lobby()
    game.drain_outbox()
    assert game.chat(red.player_id, " push mid ")
    (out,) = game.drain_outbox()
    assert (out.msg_type, out.to_team, out.to_player) == ("CHAT", "RED", None)
    assert out.data == {"team": "RED", "sender": red.name, "sender_id": red.player_id, "text": "push mid"}
    assert not game.chat(blue.player_id, "")
    assert game.drain_outbox() == []
