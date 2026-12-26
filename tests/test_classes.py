"""M3 classes: lobby selection and validation, HP, download speed (dash and speed: test_prediction.py)."""
from __future__ import annotations

import random
import time

import pytest

from common import classes, config
from server.game_state import INPUT_INVALID, PHASE_LOBBY, GameState
from server.server import GameServer
from tests.conftest import raw_hello_with_sender, wait_for
from tests.test_game_rules import GAME_MAP, run


def lobby_player(player_class: str | None = None) -> tuple[GameState, int]:
    game = GameState(random.Random(2), min_players=1)
    pid = game.add_player("Picker").player_id
    if player_class:
        game.select_class(pid, player_class)
    return game, pid


def test_new_players_start_as_the_default_class() -> None:
    game, pid = lobby_player()
    p = game.players[pid]
    assert p.player_class == config.DEFAULT_CLASS and p.hp == classes.max_hp(config.DEFAULT_CLASS)
    assert game.lobby_data()["players"][0]["class"] == config.DEFAULT_CLASS


@pytest.mark.parametrize("player_class, hp", [("hacker", 100), ("enforcer", 150), ("ghost", 75)])
def test_class_sets_max_hp_and_respawn_hp(player_class: str, hp: int) -> None:
    game, pid = lobby_player(player_class)
    game.start_match()
    p = game.players[pid]
    assert p.hp == hp == p.to_dict(game.clock)["max_hp"]
    game.damage(p, config.BULLET_DAMAGE, None)
    game.damage(p, hp, None)                       # dies...
    run(game, config.RESPAWN_SECONDS + 0.1)        # ...and respawns with the class's full HP
    assert p.alive and p.hp == hp


def test_enforcer_survives_what_kills_a_hacker() -> None:
    hits = {c: -(-classes.max_hp(c) // config.BULLET_DAMAGE) for c in config.CLASSES}
    assert hits == {"hacker": 4, "enforcer": 6, "ghost": 3}


def test_class_can_only_change_in_the_lobby() -> None:
    game, pid = lobby_player("ghost")
    game.start_match()
    game.drain_outbox()
    game.select_class(pid, "enforcer")
    assert game.players[pid].player_class == "ghost"
    notices = [o.data["text"] for o in game.drain_outbox() if o.data.get("kind") == "notice"]
    assert notices == ["You can only change class in the lobby"]


def test_class_is_kept_across_matches_and_reconnects() -> None:
    game, pid = lobby_player("enforcer")
    game.start_match()
    game.disconnect_player(pid)
    game.resume_player(pid)
    game.end_match()
    run(game, config.RESULTS_SECONDS + 0.1)
    assert game.phase == PHASE_LOBBY and game.players[pid].player_class == "enforcer"


@pytest.mark.parametrize("player_class", list(config.CLASSES))
def test_download_time_depends_on_class(player_class: str) -> None:
    game = GameState(random.Random(3))
    raider, _ = game.add_player("Raider", "RED"), game.add_player("Defender", "BLUE")
    game.select_class(raider.player_id, player_class)
    game.start_match()
    game.turrets.clear()   # download timing only: no turret shooting the raider
    raider.x, raider.y = GAME_MAP.terminal("BLUE")
    raider.protected_until = 0.0
    raider.interact = True
    seconds = classes.download_seconds(player_class)
    run(game, seconds - 0.1)
    assert raider.carrying is None and 0.8 < raider.to_dict(game.clock)["download"] < 1.0
    run(game, 0.15)
    assert raider.carrying is not None


def test_hacker_downloads_twice_as_fast() -> None:
    assert classes.download_seconds("hacker") * 2 == classes.download_seconds("enforcer") == config.DOWNLOAD_SECONDS


def test_ability_must_be_a_bool() -> None:
    game, pid = lobby_player("ghost")
    data = {"seq_in": 1, "dx": 1.0, "dy": 0.0, "aim_angle": 0.0, "fire": False, "interact": False, "ability": "yes"}
    assert game.apply_input(pid, data) == INPUT_INVALID


# ---- over the network ----------------------------------------------------------------------
def test_team_select_validates_the_class(server: GameServer) -> None:
    sock, sender, welcome = raw_hello_with_sender(server.port, {"name": "Chooser"})
    pid = welcome["data"]["player_id"]
    try:
        for bad in ({"team": None, "class": "wizard"}, {"team": None, "class": 3}, {"team": None, "class": None},
                    {"team": "GREEN", "class": "ghost"}):     # a bad team also blocks the class
            sender.send("TEAM_SELECT", bad)
        sender.send("TEAM_SELECT", {"team": None, "class": "ghost"})
        assert wait_for(lambda: server.game.players[pid].player_class == "ghost")
        time.sleep(0.1)
        assert server.game.players[pid].team == welcome["data"]["team"]   # team unchanged (null)
    finally:
        sock.close()
