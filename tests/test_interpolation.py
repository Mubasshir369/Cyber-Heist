"""Client snapshot interpolation (pure logic, fake clock)."""
from __future__ import annotations

import math

import pytest

from client.interpolation import SnapshotBuffer, lerp_angle
from common import config

DT = config.TICK_INTERVAL


def state(tick: int, x: float, aim: float = 0.0, bullet_x: float | None = None) -> dict:
    return {"tick": tick, "players": [{"id": 1, "x": x, "y": 100.0, "aim": aim, "hp": 100 - tick}],
            "bullets": [] if bullet_x is None else [{"id": 7, "x": bullet_x, "y": 0.0, "team": "RED"}],
            "cores": [], "score": {"RED": 0, "BLUE": 0}}


def feed(buffer: SnapshotBuffer, ticks: range, latency: float = 0.03, speed: float = 260.0) -> None:
    """Snapshots for a player walking right, each received `latency` after its server time."""
    for tick in ticks:
        buffer.push(state(tick, tick * DT * speed), tick * DT + latency)


def test_draws_the_world_100ms_in_the_past_blended() -> None:
    buf = SnapshotBuffer()
    feed(buf, range(0, 10))
    now = 9 * DT + 0.03 + 0.025                     # half a tick after the newest arrived
    drawn = buf.sample(now)["players"][0]
    expected_time = now - 0.03 - config.INTERP_DELAY  # server time being shown
    assert drawn["x"] == pytest.approx(expected_time * 260.0)
    assert buf.buffered_ms(now) == pytest.approx(1000 * (9 * DT - expected_time))


def test_discrete_fields_come_from_the_older_snapshot() -> None:
    buf = SnapshotBuffer()
    feed(buf, range(0, 10))
    drawn = buf.sample(5.5 * DT + 0.03 + config.INTERP_DELAY)   # shows server time 5.5 ticks
    assert drawn["players"][0]["hp"] == 100 - 5                 # hp of tick 5, not tick 6
    assert drawn["players"][0]["x"] == pytest.approx(5.5 * DT * 260.0)


def test_teleport_is_not_blended() -> None:
    buf = SnapshotBuffer()
    buf.push(state(0, 100.0), 0.0)
    buf.push(state(1, 1500.0), DT)                 # respawn on the other side of the map
    drawn = buf.sample(DT + config.INTERP_DELAY - DT / 2)   # halfway between the two
    assert drawn["players"][0]["x"] == 100.0


def test_holds_newest_when_starved_and_counts_it() -> None:
    buf = SnapshotBuffer()
    feed(buf, range(0, 5))
    drawn = buf.sample(10.0)                       # far in the future: no newer data
    assert drawn["players"][0]["x"] == pytest.approx(4 * DT * 260.0)
    assert buf.starved == 1


def test_missing_and_late_snapshots_are_counted() -> None:
    buf = SnapshotBuffer()
    buf.push(state(1, 0.0), 0.0)
    buf.push(state(4, 0.0), 0.2)                   # ticks 2 and 3 never arrived
    buf.push(state(3, 0.0), 0.21)                  # arrives after 4: ignored
    assert buf.missing_ticks == 2 and buf.late == 1 and len(buf.snapshots) == 2


def test_offset_follows_the_fastest_packet() -> None:
    buf = SnapshotBuffer()
    buf.push(state(0, 0.0), 0.08)                  # slow packet
    buf.push(state(1, 0.0), DT + 0.02)             # fast packet: offset drops at once
    assert buf.offset == pytest.approx(0.02)
    buf.push(state(2, 0.0), 2 * DT + 0.07)         # slow again: offset only drifts up a little
    assert 0.02 < buf.offset < 0.03


def test_bullets_are_blended_by_id() -> None:
    buf = SnapshotBuffer()
    buf.push(state(0, 0.0, bullet_x=0.0), 0.0)
    buf.push(state(1, 0.0, bullet_x=45.0), DT)
    drawn = buf.sample(config.INTERP_DELAY + DT / 2)
    assert drawn["bullets"][0]["x"] == pytest.approx(22.5)


def test_aim_turns_the_short_way() -> None:
    assert lerp_angle(3.0, -3.0, 0.5) == pytest.approx(math.pi, abs=1e-3)   # through pi, not through 0


def test_clear_on_new_match() -> None:
    buf = SnapshotBuffer()
    feed(buf, range(0, 5))
    buf.clear()
    assert buf.sample(1.0) is None
