"""Client prediction: the same inputs give the same position on client and server, for every class."""
from __future__ import annotations

import random

import pytest

from client.prediction import Predictor
from common import classes, config
from common.map_data import load_map
from common.physics import Motion, step_motion
from server.entities import Player
from server.game_state import GameState

GAME_MAP = load_map(config.MAP_NAME)
OPEN_FLOOR = (675.0, 275.0)   # 450 px of free floor to the right

# A path that walks into walls, slides along them, goes diagonal, and presses Q now and then.
MOVES = ([(1.0, 0.0)] * 30 + [(1.0, 1.0)] * 25 + [(0.0, -1.0)] * 40 + [(-1.0, -1.0)] * 30
         + [(0.0, 0.0)] * 5 + [(-1.0, 0.3)] * 40 + [(0.7, 0.7)] * 20)
INPUTS = [(dx, dy, i % 37 in (3, 4, 5)) for i, (dx, dy) in enumerate(MOVES)]   # (dx, dy, ability)


def server_with_player(start: tuple[float, float], player_class: str = config.DEFAULT_CLASS,
                       carrying: bool = False) -> tuple[GameState, Player]:
    game = GameState(random.Random(1), min_players=1)
    player = game.add_player("Runner")
    game.select_class(player.player_id, player_class)
    game.start_match()
    player.x, player.y = start
    if carrying:  # give it a core (test only): the carrier speed applies
        core = next(iter(game.cores.values()))
        player.carrying, core.carrier_id = core.core_id, player.player_id
    return game, player


def run_server(game: GameState, player: Player, inputs: list[tuple[float, float, bool]],
               first_seq: int = 1) -> list[tuple[float, float]]:
    """One INPUT per tick, as the real client sends them. Returns the position after each tick."""
    path = []
    for seq, (dx, dy, ability) in enumerate(inputs, start=first_seq):
        game.apply_input(player.player_id, {"seq_in": seq, "dx": dx, "dy": dy, "aim_angle": 0.0,
                                            "fire": False, "interact": False, "ability": ability})
        game.step(config.TICK_INTERVAL)
        path.append((player.x, player.y))
    return path


def start_predictor(start: tuple[float, float], player_class: str = config.DEFAULT_CLASS,
                    carrying: bool = False) -> Predictor:
    predictor = Predictor(GAME_MAP)
    predictor.reconcile(Motion(*start), ack=0, player_class=player_class, carrying=carrying)
    return predictor


def run_client(predictor: Predictor, inputs: list[tuple[float, float, bool]]) -> list[tuple[float, float]]:
    path = []
    for seq, (dx, dy, ability) in enumerate(inputs, start=1):
        predictor.apply_input(seq, dx, dy, ability)
        path.append(predictor.pos)
    return path


def server_records(game: GameState, player: Player, inputs: list[tuple[float, float, bool]]) -> list[dict]:
    """Run the server and keep what each tick's STATE would tell this player."""
    records = []
    for seq, (dx, dy, ability) in enumerate(inputs, start=1):
        game.apply_input(player.player_id, {"seq_in": seq, "dx": dx, "dy": dy, "aim_angle": 0.0,
                                            "fire": False, "interact": False, "ability": ability})
        game.step(config.TICK_INTERVAL)
        records.append({"motion": Motion(player.x, player.y, player.dash_ticks, player.ability_cooldown,
                                         player.stun_ticks),
                        "ack": player.last_applied_seq, "tick": game.tick, "carrying": player.carrying is not None,
                        "walls": [(frozenset(w.tiles), w.until_tick) for w in game.firewalls]})
    return records


def run_client_with_states(start: tuple[float, float], player_class: str, carrying: bool, start_tick: int,
                           inputs: list[tuple[float, float, bool]], records: list[dict], lag: int):
    """Like the real client: predict each input at once; the STATE for input i arrives `lag` inputs later."""
    predictor = Predictor(GAME_MAP)
    predictor.reconcile(Motion(*start), ack=0, player_class=player_class, carrying=carrying, tick=start_tick)
    path = []
    for seq, (dx, dy, ability) in enumerate(inputs, start=1):
        predictor.apply_input(seq, dx, dy, ability)
        if seq > lag:
            r = records[seq - lag - 1]
            predictor.reconcile(r["motion"], r["ack"], player_class, r["carrying"], r["tick"], r["walls"])
        path.append(predictor.pos)
    return path, predictor


# ---- the same inputs, the same positions -----------------------------------------------------
@pytest.mark.parametrize("player_class", list(config.CLASSES))
@pytest.mark.parametrize("carrying", [False, True])
@pytest.mark.parametrize("start", [GAME_MAP.spawn_points("RED")[0], GAME_MAP.spawn_points("BLUE")[0], OPEN_FLOOR])
def test_same_inputs_same_position_for_every_class(start, player_class: str, carrying: bool) -> None:
    """Q is pressed now and then: Ghosts dash, Hackers throw EMPs, Enforcers place firewalls."""
    game, player = server_with_player(start, player_class, carrying)
    start_tick = game.tick
    records = server_records(game, player, INPUTS)
    for lag in (0, 1, 3):
        path, predictor = run_client_with_states(start, player_class, carrying, start_tick, INPUTS, records, lag)
        assert path == [(r["motion"].x, r["motion"].y) for r in records], lag   # exactly equal, every tick
        assert predictor.corrections == 0, lag


def test_enforcer_inputs_really_place_walls() -> None:
    """Guards the test above: the Enforcer's Q presses must actually create firewalls."""
    game, player = server_with_player(OPEN_FLOOR, "enforcer")
    records = server_records(game, player, INPUTS)
    assert any(r["walls"] for r in records)


def test_walking_into_a_firewall_until_it_expires() -> None:
    """Blocked by my own wall for 10 s, then through it: replays cross the expiry tick, still 0 fixes."""
    game, player = server_with_player(OPEN_FLOOR, "enforcer")
    inputs = [(0.0, 0.0, True)] + [(1.0, 0.0, False)] * (classes.FIREWALL_TICKS + 30)
    start_tick = game.tick
    records = server_records(game, player, inputs)
    assert records[0]["walls"], "the firewall was placed"
    stop_x = records[100]["motion"].x
    assert stop_x < OPEN_FLOOR[0] + config.FIREWALL_DISTANCE                 # held up by the wall...
    assert records[-1]["motion"].x > stop_x + 2 * config.TILE_SIZE           # ...and through after it expired
    # lag = ticks until the STATE that shows the new wall arrives. The client doesn't predict its own
    # wall placement, so walking straight into it would show one correction from about 6 ticks
    # (300 ms round trip) on; a LAN is 1-2 ticks. The wall sits FIREWALL_DISTANCE ahead to allow for that.
    for lag in (1, 3, 5):
        path, predictor = run_client_with_states(OPEN_FLOOR, "enforcer", False, start_tick, inputs, records, lag)
        assert path == [(r["motion"].x, r["motion"].y) for r in records] and predictor.corrections == 0, lag


def test_stun_from_state_is_replayed() -> None:
    """Being stunned is told by STATE (someone else's EMP); replay keeps me still for the stun ticks."""
    predictor = start_predictor(OPEN_FLOOR)
    for seq in range(1, 4):
        predictor.apply_input(seq, 1.0, 0.0)
    predictor.reconcile(Motion(*OPEN_FLOOR, stun_ticks=5), ack=0, player_class=config.DEFAULT_CLASS,
                        carrying=False)
    assert predictor.pos == OPEN_FLOOR and predictor.motion.stun_ticks == 2


def test_classes_really_move_at_different_speeds() -> None:
    """Guards the test above: if the class were ignored somewhere, these distances would match."""
    distances = {}
    for player_class in config.CLASSES:
        game, player = server_with_player(OPEN_FLOOR, player_class)
        run_server(game, player, [(1.0, 0.0, False)] * 10)
        distances[player_class] = player.x - OPEN_FLOOR[0]
    for player_class, distance in distances.items():
        assert distance == pytest.approx(10 * classes.move_speed(player_class, False, False) * config.TICK_INTERVAL)
    assert distances["enforcer"] < distances["hacker"] < distances["ghost"]


def test_ghost_dash_is_predicted_and_then_on_cooldown() -> None:
    game, player = server_with_player(OPEN_FLOOR, "ghost")
    predictor = start_predictor(OPEN_FLOOR, "ghost")
    inputs = [(1.0, 0.0, True)] * 10           # Q held the whole time
    assert run_client(predictor, inputs) == run_server(game, player, inputs)
    normal = classes.move_speed("ghost", False, False) * config.TICK_INTERVAL
    dashed = player.x - OPEN_FLOOR[0]
    expected = classes.DASH_TICKS * normal * config.DASH_SPEED_MULT + (10 - classes.DASH_TICKS) * normal
    assert dashed == pytest.approx(expected)    # one dash only: then the cooldown runs
    assert player.ability_cooldown == predictor.motion.ability_cooldown == classes.DASH_COOLDOWN_TICKS - 9


def test_only_the_ghost_can_dash() -> None:
    for player_class in ("hacker", "enforcer"):
        m = step_motion(GAME_MAP, Motion(*OPEN_FLOOR), 1.0, 0.0, True, player_class, False)
        assert (m.dash_ticks, m.ability_cooldown) == (0, 0)


def test_dash_needs_movement_and_does_not_waste_the_cooldown() -> None:
    m = step_motion(GAME_MAP, Motion(*OPEN_FLOOR), 0.0, 0.0, True, "ghost", False)
    assert (m.x, m.y, m.dash_ticks, m.ability_cooldown) == (*OPEN_FLOOR, 0, 0)


def test_no_single_tick_moves_more_than_a_tile() -> None:
    """move_with_collision needs steps shorter than a tile, even for a dashing Ghost."""
    fastest = max(classes.move_speed(c, False, dashing=True) for c in config.CLASSES)
    assert fastest * config.TICK_INTERVAL < config.TILE_SIZE


# ---- reconciliation --------------------------------------------------------------------------
def test_reconcile_mid_dash_replays_from_the_server_dash_state() -> None:
    """The STATE arrives in the middle of a dash: replay must continue that dash, not start over."""
    game, player = server_with_player(OPEN_FLOOR, "ghost")
    inputs = [(1.0, 0.0, True)] * 3 + [(1.0, 0.0, False)] * 5
    predictor = start_predictor(OPEN_FLOOR, "ghost")
    run_client(predictor, inputs)
    before = predictor.pos
    run_server(game, player, inputs[:2])        # server has applied 1..2: dash still going
    assert player.dash_ticks > 0
    predictor.reconcile(Motion(player.x, player.y, player.dash_ticks, player.ability_cooldown), ack=2,
                        player_class="ghost", carrying=False)
    assert predictor.pos == before and predictor.corrections == 0


def test_reconcile_with_lagging_server_replays_unacked_inputs() -> None:
    start = GAME_MAP.spawn_points("RED")[0]
    game, player = server_with_player(start)
    server_path = run_server(game, player, INPUTS[:40])
    predictor = start_predictor(start)
    run_client(predictor, INPUTS[:45])
    before = predictor.pos
    predictor.reconcile(Motion(*server_path[-1], player.dash_ticks, player.ability_cooldown), ack=40,
                        player_class=config.DEFAULT_CLASS, carrying=False)
    assert predictor.pos == before and predictor.corrections == 0
    assert [seq for seq, *_ in predictor.pending] == [41, 42, 43, 44, 45]


def test_class_change_is_picked_up_from_state() -> None:
    """If the STATE says Enforcer, replay uses the Enforcer's speed even if we predicted as Hacker."""
    predictor = start_predictor(OPEN_FLOOR, "hacker")
    predictor.apply_input(1, 1.0, 0.0)
    predictor.reconcile(Motion(*OPEN_FLOOR), ack=0, player_class="enforcer", carrying=False)
    expected = OPEN_FLOOR[0] + classes.move_speed("enforcer", False, False) * config.TICK_INTERVAL
    assert predictor.pos[0] == pytest.approx(expected)


def test_server_disagrees_client_snaps_to_server_and_replays() -> None:
    """E.g. the server never got input 3: its position wins, inputs after the ack are replayed."""
    predictor = start_predictor(OPEN_FLOOR)
    for seq in range(1, 6):
        predictor.apply_input(seq, 1.0, 0.0)
    step = config.PLAYER_SPEED * config.TICK_INTERVAL
    server_x = OPEN_FLOOR[0] + 2 * step         # server: only 2 steps by ack 3
    predictor.reconcile(Motion(server_x, OPEN_FLOOR[1]), ack=3, player_class=config.DEFAULT_CLASS, carrying=False)
    assert predictor.pos == pytest.approx((server_x + 2 * step, OPEN_FLOOR[1]))   # + inputs 4 and 5
    assert predictor.corrections == 1 and predictor.last_error == pytest.approx(step)


def test_correction_is_blended_on_screen_not_jumped() -> None:
    predictor = start_predictor(OPEN_FLOOR)
    predictor.apply_input(1, 1.0, 0.0)
    shown = predictor.drawn_position(1.0, 0.0)
    predictor.reconcile(Motion(*OPEN_FLOOR), ack=1, player_class=config.DEFAULT_CLASS, carrying=False)
    assert predictor.drawn_position(1.0, 0.0) == pytest.approx(shown)  # no jump this frame
    for _ in range(60):                                                # one second later
        drawn = predictor.drawn_position(1.0, 1 / 60)
    assert drawn == pytest.approx(OPEN_FLOOR, abs=0.01)


def test_respawn_teleport_is_not_blended() -> None:
    predictor = start_predictor(OPEN_FLOOR)
    spawn = GAME_MAP.spawn_points("RED")[0]
    predictor.reconcile(Motion(*spawn), ack=0, player_class=config.DEFAULT_CLASS, carrying=False)
    assert predictor.drawn_position(1.0, 0.0) == pytest.approx(spawn)


def test_rounded_server_position_next_to_a_wall_still_slides() -> None:
    """STATE rounds x/y to 0.1 px. A player flush against a wall must not end up 'inside' it
    on the client, or prediction would refuse to slide along the wall while the server does."""
    for start in (GAME_MAP.spawn_points("RED")[0], OPEN_FLOOR, GAME_MAP.spawn_points("BLUE")[0]):
        for push in ((-1.0, 0.0), (1.0, 0.0), (0.0, -1.0), (0.0, 1.0)):
            slide = (push[1], push[0], False)                 # at right angles to the push
            game, player = server_with_player(start)
            run_server(game, player, [(*push, False)] * 20)   # walk into the wall
            predictor = start_predictor((round(player.x, 1), round(player.y, 1)))   # as STATE sends it
            predictor.apply_input(1, *slide)
            server_after = run_server(game, player, [slide], first_seq=21)[-1]
            assert predictor.pos == pytest.approx(server_after, abs=0.1), (start, push)


def test_no_dash_while_carrying_a_core() -> None:
    assert config.DASH_WHILE_CARRYING is False
    game, player = server_with_player(OPEN_FLOOR, "ghost", carrying=True)
    predictor = start_predictor(OPEN_FLOOR, "ghost", carrying=True)
    inputs = [(1.0, 0.0, True)] * 6             # Q held while carrying
    assert run_client(predictor, inputs) == run_server(game, player, inputs)
    carrier_speed = classes.move_speed("ghost", carrying=True, dashing=False)
    assert player.x - OPEN_FLOOR[0] == pytest.approx(6 * carrier_speed * config.TICK_INTERVAL)   # no burst
    assert (player.dash_ticks, player.ability_cooldown) == (0, 0)   # cooldown not wasted


def test_dash_while_carrying_flag_turns_it_back_on(monkeypatch) -> None:
    monkeypatch.setattr(config, "DASH_WHILE_CARRYING", True)
    m = step_motion(GAME_MAP, Motion(*OPEN_FLOOR), 1.0, 0.0, True, "ghost", carrying=True)
    assert m.dash_ticks == classes.DASH_TICKS - 1


def test_input_sent_before_the_first_state_is_replayed_not_lost() -> None:
    """MATCH_START, then INPUT 1 goes out before any STATE: the server applies it, so the predictor
    must remember it (and replay it at the first STATE) or the next STATE looks like a misprediction."""
    game, player = server_with_player(OPEN_FLOOR)
    predictor = Predictor(GAME_MAP)
    predictor.apply_input(1, 1.0, 0.0)                    # no position yet: only remembered
    first = Motion(player.x, player.y)                    # first STATE: the server had not applied it yet
    predictor.reconcile(first, ack=0, player_class=config.DEFAULT_CLASS, carrying=False, tick=game.tick)
    assert predictor.pos[0] > first.x                     # replayed on top of the server position
    run_server(game, player, [(1.0, 0.0, False)])
    predictor.apply_input(2, 1.0, 0.0)
    predictor.reconcile(Motion(player.x, player.y), ack=1, player_class=config.DEFAULT_CLASS, carrying=False,
                        tick=game.tick)
    assert predictor.corrections == 0
