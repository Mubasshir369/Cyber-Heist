"""M3 input queue: the server applies exactly one INPUT per tick, and client prediction still matches."""
from __future__ import annotations

from client.prediction import Predictor
from common import classes, config
from common.physics import Motion
from server.entities import Player
from server.game_state import GameState
from tests.test_game_rules import GAME_MAP, run
from tests.test_prediction import OPEN_FLOOR, server_with_player

TICK = config.TICK_INTERVAL


def send(game: GameState, p: Player, seq: int, dx: float = 0.0, dy: float = 0.0, **extra: object) -> str:
    data = {"seq_in": seq, "dx": dx, "dy": dy, "aim_angle": 0.0, "fire": False, "interact": False, **extra}
    return game.apply_input(p.player_id, data)


def state_for(game: GameState, p: Player) -> dict:
    """What the STATE of this tick tells the player about itself."""
    return {"server": Motion(p.x, p.y, p.dash_ticks, p.ability_cooldown, p.stun_ticks),
            "ack": p.last_applied_seq, "player_class": p.player_class, "carrying": p.carrying is not None,
            "tick": game.tick, "walls": [(frozenset(w.tiles), w.until_tick) for w in game.firewalls]}


def predictor_at(game: GameState, p: Player) -> Predictor:
    predictor = Predictor(GAME_MAP)
    predictor.reconcile(**state_for(game, p))
    return predictor


def test_two_inputs_inside_one_tick_are_applied_over_two_ticks_with_0_fixes() -> None:
    game, p = server_with_player(OPEN_FLOOR)
    predictor = predictor_at(game, p)
    step = classes.move_speed(p.player_class, False, False) * TICK
    for seq in (1, 2):                    # network jitter: both arrive before the next tick
        predictor.apply_input(seq, 1.0, 0.0)
        send(game, p, seq, dx=1.0)
    game.step(TICK)
    assert (p.x, p.last_applied_seq, len(p.inputs)) == (OPEN_FLOOR[0] + step, 1, 1)   # only the first
    predictor.reconcile(**state_for(game, p))
    game.step(TICK)
    assert (p.x, p.last_applied_seq, len(p.inputs)) == (OPEN_FLOOR[0] + 2 * step, 2, 0)  # then the second
    predictor.reconcile(**state_for(game, p))
    assert predictor.pos == (p.x, p.y) and predictor.corrections == 0


def test_a_late_input_freezes_the_tick_and_the_replay_still_matches() -> None:
    """A Ghost mid-dash: input 2 arrives a tick late. The empty tick changes nothing (not even the
    dash timer), so the client, which steps once per input, needs no fix."""
    game, p = server_with_player(OPEN_FLOOR, "ghost")
    predictor = predictor_at(game, p)
    inputs = [(1.0, 0.0, True), (1.0, 0.0, False), (1.0, 0.0, False), (1.0, 0.0, False)]
    for seq, (dx, dy, q) in enumerate(inputs, start=1):
        predictor.apply_input(seq, dx, dy, q)
    send(game, p, 1, dx=1.0, ability=True)
    game.step(TICK)
    predictor.reconcile(**state_for(game, p))
    dash, cooldown, x = p.dash_ticks, p.ability_cooldown, p.x
    assert dash > 0
    game.step(TICK)                         # empty queue: no movement, timers frozen, ack unchanged
    assert (p.x, p.dash_ticks, p.ability_cooldown, p.last_applied_seq) == (x, dash, cooldown, 1)
    predictor.reconcile(**state_for(game, p))
    for seq in (2, 3, 4):
        send(game, p, seq, dx=1.0)
    for _ in range(3):
        game.step(TICK)
        predictor.reconcile(**state_for(game, p))
    assert p.last_applied_seq == 4 and predictor.pos == (p.x, p.y) and predictor.corrections == 0


def test_held_fire_and_e_keep_their_state_on_an_empty_tick() -> None:
    game, p = server_with_player(GAME_MAP.terminal("BLUE"))     # RED player on the enemy terminal
    p.protected_until = 0.0
    send(game, p, 1, fire=True, interact=True)
    game.step(TICK)
    assert p.download is not None
    progress, next_shot = p.download, p.next_fire_at
    run(game, 0.5)                                              # no new INPUT for 10 ticks
    assert p.download > progress and p.next_fire_at > next_shot       # still downloading and shooting
    assert (p.x, p.y) == GAME_MAP.terminal("BLUE")              # but no movement


def test_full_queue_drops_the_oldest_and_counts_it() -> None:
    game, p = server_with_player(OPEN_FLOOR)
    for seq in range(1, 7):                                     # 6 inputs before one tick
        send(game, p, seq, dx=1.0)
    assert [i["seq"] for i in p.inputs] == [3, 4, 5, 6]         # cap 4: 1 and 2 dropped
    assert p.input_drops == game.input_drops == 2
    game.step(TICK)
    assert p.last_applied_seq == 3 and p.last_input_seq == 6    # ack = last applied, not last received
    assert send(game, p, 5) == "stale"                          # still older than what was received


def test_queue_is_cleared_on_phase_change_and_on_reconnect() -> None:
    game, p = server_with_player(OPEN_FLOOR)
    send(game, p, 1, dx=1.0)
    game.end_match()
    assert not p.inputs
    game.start_match()
    send(game, p, 2, dx=1.0)
    game.disconnect_player(p.player_id)
    game.resume_player(p.player_id)
    assert not p.inputs and p.last_input_seq == p.last_applied_seq == 0


def test_inputs_outside_a_match_are_not_queued() -> None:
    """Bots send INPUT in the lobby too: nothing consumes them there, so they must not count as drops."""
    game, p = server_with_player(OPEN_FLOOR)
    game.end_match()
    for seq in range(1, 10):
        assert send(game, p, seq, dx=1.0) == "ok"
    assert not p.inputs and p.input_drops == 0 and p.last_input_seq == 9
