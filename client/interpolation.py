"""Snapshot interpolation: draw the world ~100 ms in the past, blended between two STATEs.

Why: STATE arrives 20 times a second, the screen draws 60 times a second, and the network
adds jitter. Drawing only the newest STATE makes other players jump every 50 ms. Instead
we keep a short buffer and draw the moment `INTERP_DELAY` behind the newest data, where
there is (almost) always a snapshot before and after: positions are blended between them.

Time base: each STATE has the server's `tick`; tick x TICK_INTERVAL is "server time". The
client estimates offset = local receive time - server time. The smallest offset seen is the
least-delayed packet, so we follow new minimums at once and drift slowly upward otherwise
(in case latency really grew).

No pygame and no sockets here, so the logic is unit-tested with fake times.
"""
from __future__ import annotations

import math
from collections import deque
from typing import Any

from common import config


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def lerp_angle(a: float, b: float, t: float) -> float:
    """Blend two angles the short way round (from +3.1 to -3.1 rad is a small turn)."""
    return a + math.remainder(b - a, math.tau) * t


class SnapshotBuffer:
    """Recent STATE snapshots with their server time; sample(now) returns a blended state."""

    def __init__(self, delay: float = config.INTERP_DELAY, size: int = config.SNAPSHOT_BUFFER_SIZE) -> None:
        self.delay = delay
        self.snapshots: deque[tuple[float, dict[str, Any]]] = deque(maxlen=size)  # (server_time, state)
        self.offset: float | None = None   # local time - server time
        self.missing_ticks = 0             # gaps in the tick numbers (snapshots lost or dropped)
        self.late = 0                      # STATEs older than one we already had (ignored)
        self.starved = 0                   # frames with no newer snapshot to blend toward

    def clear(self) -> None:
        """Forget everything (new match, or reconnected)."""
        self.snapshots.clear()
        self.offset = None

    def push(self, state: dict[str, Any], now: float) -> None:
        """Add a STATE received at local time `now`."""
        server_time = state["tick"] * config.TICK_INTERVAL
        if self.snapshots:
            last_tick = self.snapshots[-1][1]["tick"]
            if state["tick"] <= last_tick:
                if state["tick"] < last_tick - config.SNAPSHOT_BUFFER_SIZE:  # server restarted its ticks
                    self.clear()
                else:
                    self.late += 1
                    return
            elif state["tick"] > last_tick + 1:
                self.missing_ticks += state["tick"] - last_tick - 1
        sample = now - server_time
        if self.offset is None or sample < self.offset:
            self.offset = sample
        else:
            self.offset += (sample - self.offset) * config.CLOCK_OFFSET_DRIFT
        self.snapshots.append((server_time, state))

    def render_time(self, now: float) -> float | None:
        """The server time to draw at local time `now`."""
        if self.offset is None:
            return None
        return now - self.offset - self.delay

    def buffered_ms(self, now: float) -> float:
        """How far the newest snapshot is ahead of what we draw (ideally about the delay)."""
        rt = self.render_time(now)
        if rt is None or not self.snapshots:
            return 0.0
        return (self.snapshots[-1][0] - rt) * 1000.0

    def sample(self, now: float) -> dict[str, Any] | None:
        """The world as it was at render_time(now), blended between the two snapshots around it."""
        rt = self.render_time(now)
        if rt is None or not self.snapshots:
            return None
        if rt <= self.snapshots[0][0]:
            return self.snapshots[0][1]
        for (t0, s0), (t1, s1) in zip(self.snapshots, list(self.snapshots)[1:]):
            if t0 <= rt <= t1:
                return blend(s0, s1, (rt - t0) / (t1 - t0))
        self.starved += 1                 # nothing newer yet: hold the newest (no guessing ahead)
        return self.snapshots[-1][1]


def blend(old: dict[str, Any], new: dict[str, Any], t: float) -> dict[str, Any]:
    """`old` with positions moved fraction t toward `new`. Everything else (hp, score) comes from `old`,
    so what is drawn is consistent with the moment being shown."""
    out = dict(old)
    for key in ("players", "bullets", "cores", "emps"):
        new_by_id = {item["id"]: item for item in new.get(key, [])}
        out[key] = [_blend_item(item, new_by_id.get(item["id"]), t) for item in old.get(key, [])]
    return out


def _blend_item(item: dict[str, Any], nxt: dict[str, Any] | None, t: float) -> dict[str, Any]:
    """Move one entity toward its next position, unless it is gone or teleported (respawn, core return)."""
    if nxt is None:
        return item
    if math.hypot(nxt["x"] - item["x"], nxt["y"] - item["y"]) > config.INTERP_SNAP_DISTANCE:
        return item  # a jump, not a movement: show it when we reach the new snapshot
    out = dict(item)
    out["x"], out["y"] = lerp(item["x"], nxt["x"], t), lerp(item["y"], nxt["y"], t)
    if "aim" in item:  # players
        out["aim"] = lerp_angle(item["aim"], nxt["aim"], t)
    return out
