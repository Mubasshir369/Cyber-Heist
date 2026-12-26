"""M1 game rule tests: team balancing, names, input validation, world clamping."""
from __future__ import annotations

import random

from common import config
from server.game_state import INPUT_CLAMPED, INPUT_INVALID, INPUT_OK, INPUT_STALE, GameState, validate_name


def make_state() -> GameState:
    return GameState(random.Random(42))


def inp(**fields: object) -> dict:
    """A valid INPUT data dict, with some fields overridden."""
    data = {"seq_in": 1, "dx": 0.0, "dy": 0.0, "aim_angle": 0.0, "fire": False, "interact": False, "ability": False}
    data.update(fields)
    return data


def test_lobby_joiners_are_unassigned_and_pick_a_team() -> None:
    game = make_state()
    players = [game.add_player(f"P{i}") for i in range(3)]
    assert all(p.team is None for p in players)
    assert [p["team"] for p in game.lobby_data()["players"]] == [None, None, None]
    game.drain_outbox()
    game.set_ready(players[0].player_id, True)                       # refused: no team yet
    assert not players[0].ready
    assert [o.data["kind"] for o in game.drain_outbox()] == ["notice"]
    assert game.chat(players[0].player_id, "hi") and [o.msg_type for o in game.drain_outbox()] == ["EVENT"]
    game.select_team(players[0].player_id, "BLUE")                   # 1 or 2 in the client
    game.select_team(players[1].player_id, "RED")
    game.set_ready(players[0].player_id, True)
    game.set_ready(players[1].player_id, True)
    assert players[0].team == "BLUE" and players[0].ready
    assert not game.can_start()                                      # P2 is connected and unassigned


def test_late_joiners_go_to_the_smaller_team_with_random_ties() -> None:
    firsts = set()
    for seed in range(20):
        game = GameState(random.Random(seed))
        game.add_player("A", "RED"), game.add_player("B", "BLUE"), game.add_player("C", "RED")
        game.start_match()
        assert game.add_player("Late").team == "BLUE"                # the smaller team
        firsts.add(game.add_player("Tie").team)                      # 2-2: either
    assert firsts == {"RED", "BLUE"}                                 # never always RED


def test_a_held_unassigned_slot_gets_a_team_when_the_match_starts() -> None:
    game = make_state()
    a, b, held = game.add_player("A", "RED"), game.add_player("B", "BLUE"), game.add_player("Held")
    game.disconnect_player(held.player_id)
    game.start_match()
    assert held.team in ("RED", "BLUE")


def test_name_validation_and_duplicates() -> None:
    assert validate_name("Alice_1") is None
    assert validate_name("") is not None
    assert validate_name("x" * (config.NAME_MAX_LEN + 1)) is not None
    assert validate_name("bad name!") is not None
    assert validate_name(42) is not None
    game = make_state()
    game.add_player("Alice")
    assert game.name_taken("alice")


def test_input_is_validated_and_normalised() -> None:
    game = make_state()
    player = game.add_player("Cheater")
    game.start_match()                                            # INPUTs are queued only in a match
    for bad in (inp(dx="fast"), inp(dx=float("nan")), inp(dx=True), inp(aim_angle=float("inf")),
                inp(fire="yes"), inp(seq_in="1"), {"seq_in": 1, "dx": 0, "dy": 0}):  # last: missing fields
        assert game.apply_input(player.player_id, bad) == INPUT_INVALID
    assert not player.inputs                                     # nothing was queued
    assert game.apply_input(player.player_id, inp(seq_in=1, dx=50, dy=50)) == INPUT_CLAMPED  # speed hack
    queued = player.inputs[-1]
    assert abs((queued["dx"] ** 2 + queued["dy"] ** 2) ** 0.5 - 1.0) < 1e-9   # still at most full speed
    assert game.apply_input(player.player_id, inp(seq_in=2, dx=0.5, dy=0)) == INPUT_OK


def test_ack_input_only_increases() -> None:
    game = make_state()
    player = game.add_player("Acker")
    game.start_match()
    assert game.apply_input(player.player_id, inp(seq_in=10, dx=1)) == INPUT_OK
    assert game.apply_input(player.player_id, inp(seq_in=3, dx=-1)) == INPUT_STALE   # replayed/old input
    assert player.last_input_seq == 10 and [i["dx"] for i in player.inputs] == [1.0]
