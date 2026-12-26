"""M3 overtime: a tie at 0:00 goes on until the next capture (that team wins), at most OVERTIME_SECONDS."""
from __future__ import annotations

import pytest

from common import config
from server.entities import CORE_CARRIED
from server.game_state import PHASE_MATCH, PHASE_RESULTS, GameState
from tests.test_game_rules import GAME_MAP, carrying_raider, make_raider, run

TICK = config.TICK_INTERVAL


def reach_zero(game: GameState) -> None:
    """Fast-forward the match timer to 0:00 (the next tick ends regular time)."""
    game.match_end_at = game.clock + TICK / 2
    game.step(TICK)


def messages(game: GameState, msg_type: str, kind: str | None = None) -> list[dict]:
    return [o.data for o in game.drain_outbox()
            if o.msg_type == msg_type and (kind is None or o.data.get("kind") == kind)]


def test_tie_at_zero_starts_overtime() -> None:
    game, *_ = make_raider()
    game.drain_outbox()
    reach_zero(game)
    assert game.phase == PHASE_MATCH and game.overtime
    out = game.drain_outbox()
    overtime = [o.data for o in out if o.data.get("kind") == "overtime"]
    assert overtime == [{"kind": "overtime", "seconds": config.OVERTIME_SECONDS, "score": {"RED": 0, "BLUE": 0}}]
    assert not [o for o in out if o.msg_type == "MATCH_END"]
    state = game.snapshot()
    assert state["overtime"] is True and state["time_left"] == pytest.approx(config.OVERTIME_SECONDS, abs=TICK)


def test_no_tie_at_zero_ends_on_time() -> None:
    game, *_ = make_raider()
    game.score["RED"] = 1
    reach_zero(game)
    assert game.phase == PHASE_RESULTS and not game.overtime
    end = messages(game, "MATCH_END")[0]
    assert (end["winner"], end["reason"]) == ("RED", "time")


def test_first_capture_in_overtime_wins_at_once() -> None:
    game, raider, defender, core = carrying_raider()   # carrying across 0:00: it still counts
    game.score = {"RED": 1, "BLUE": 1}
    reach_zero(game)
    assert game.overtime and core.state == CORE_CARRIED
    run(game, 3.0)                                       # overtime goes on while nobody scores
    assert game.phase == PHASE_MATCH
    raider.x, raider.y = GAME_MAP.spawn_points("RED")[0]  # into the RED base
    game.step(TICK)
    assert game.phase == PHASE_RESULTS
    end = messages(game, "MATCH_END")[0]
    assert (end["winner"], end["reason"], end["score"]) == ("RED", "overtime_capture", {"RED": 2, "BLUE": 1})


def test_overtime_cap_ends_in_a_draw() -> None:
    game, *_ = make_raider()
    reach_zero(game)
    run(game, config.OVERTIME_SECONDS - 1.0)
    assert game.phase == PHASE_MATCH and game.overtime and game.time_left() == pytest.approx(1.0, abs=TICK)
    run(game, 1.0 + TICK)                                # + one tick: float clock rounding
    assert game.phase == PHASE_RESULTS
    ends = messages(game, "MATCH_END")
    assert len(ends) == 1 and (ends[0]["winner"], ends[0]["reason"]) == ("DRAW", "overtime_draw")


def test_two_captures_in_the_same_overtime_tick_end_the_match_once() -> None:
    game, raider, defender, core = carrying_raider()
    blue_core = next(c for c in game.cores.values() if c.team == "RED" and c.state != CORE_CARRIED)
    blue_core.state, blue_core.carrier_id, defender.carrying = CORE_CARRIED, defender.player_id, blue_core.core_id
    reach_zero(game)
    raider.x, raider.y = GAME_MAP.spawn_points("RED")[0]
    defender.x, defender.y = GAME_MAP.spawn_points("BLUE")[0]
    game.step(TICK)
    ends = messages(game, "MATCH_END")
    assert len(ends) == 1 and sum(game.score.values()) == 1 and ends[0]["reason"] == "overtime_capture"


def test_overtime_is_configurable_and_reset_by_the_next_match() -> None:
    game = GameState(overtime_seconds=10.0)
    game.add_player("A"), game.add_player("B")
    game.start_match()
    reach_zero(game)
    assert game.time_left() == pytest.approx(10.0, abs=TICK)
    run(game, 10.0)
    assert game.phase == PHASE_RESULTS
    game.start_match()
    assert not game.overtime and game.snapshot()["overtime"] is False
    assert game._match_start_data()["overtime"] is False
