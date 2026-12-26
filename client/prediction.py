"""Client-side prediction for the local player only (other players stay interpolated).

Without prediction, my own player moves one round trip + 100 ms after I press a key.
With it, every INPUT I send is also applied locally at once, using the same movement
code as the server (common/physics.step_motion: class speed, carrying, Ghost dash), one tick
per INPUT.

The server stays authoritative. Each STATE says where the server has me (x, y, dash, ability
cooldown and stun in ticks, my class), the firewalls with the tick they end, the server tick,
and the last INPUT it applied (ack_input). Replayed step i is server tick STATE.tick + i, so it
collides with exactly the walls the server will have on that tick, even one that expires mid-replay. Reconcile = snap to the server's position, then replay
the inputs it has not applied yet. If the result differs from what I was showing, the
difference is a correction: the position is right at once, and only the drawing blends
the jump away over PREDICTION_SMOOTHING seconds so it doesn't jerk.

No pygame and no sockets here: tests run the same inputs through this and the server.
"""
from __future__ import annotations

import math
from collections import deque

from common import config
from common.map_data import GameMap
from common.physics import Motion, Tile, normalise_direction, step_motion


class Predictor:
    """Predicted position of my player, reconciled with every STATE."""

    def __init__(self, game_map: GameMap) -> None:
        self.map = game_map
        self.pending: deque[tuple[int, float, float, bool]] = deque(maxlen=config.PREDICTION_MAX_PENDING)
        self.motion: Motion | None = None               # predicted now (after the last INPUT)
        self.prev: tuple[float, float] | None = None   # position before the last INPUT (smooth drawing)
        self.player_class = config.DEFAULT_CLASS        # from the last STATE: decides the speed
        self.carrying = False                           # carriers are slower (from the last STATE)
        self.tick = 0                                   # server tick of self.motion
        self.walls: list[tuple[frozenset[Tile], int]] = []   # (tiles, until_tick) from the last STATE
        self.error = (0.0, 0.0)                         # visual offset still being blended away
        self.corrections = 0
        self.last_error = 0.0

    def reset(self) -> None:
        """Stop predicting (dead, between matches, reconnected): wait for the next STATE."""
        self.pending.clear()
        self.motion = None
        self.prev = None
        self.error = (0.0, 0.0)

    @property
    def active(self) -> bool:
        return self.motion is not None

    @property
    def pos(self) -> tuple[float, float] | None:
        return None if self.motion is None else (self.motion.x, self.motion.y)

    def blocked_at(self, tick: int) -> frozenset[Tile]:
        """Firewall tiles that block on server tick `tick` (the server's rule: tick < until_tick)."""
        return frozenset(tile for tiles, until in self.walls if tick < until for tile in tiles)

    def _step(self, m: Motion, dx: float, dy: float, ability: bool, tick: int) -> Motion:
        return step_motion(self.map, m, dx, dy, ability, self.player_class, self.carrying,
                           blocked=self.blocked_at(tick))

    def apply_input(self, seq: int, dx: float, dy: float, ability: bool = False) -> None:
        """An INPUT was just sent: move one tick now, and remember it for replay.

        Before the first STATE (no position yet) it is only remembered: the server may apply it before
        that STATE's ack, and reconcile() replays whatever the server hasn't applied."""
        dx, dy = normalise_direction(dx, dy)
        self.pending.append((seq, dx, dy, ability))
        if self.motion is None:
            return
        self.prev = self.pos
        self.tick += 1
        self.motion = self._step(self.motion, dx, dy, ability, self.tick)

    def reconcile(self, server: Motion, ack: int, player_class: str, carrying: bool, tick: int = 0,
                  walls: list[tuple[frozenset[Tile], int]] | None = None) -> None:
        """Snap to the server's state at `tick`, then replay the inputs it has not applied yet."""
        self.player_class, self.carrying = player_class, carrying
        self.walls = walls or []
        while self.pending and self.pending[0][0] <= ack:
            self.pending.popleft()
        m = server
        for i, (_, dx, dy, ability) in enumerate(self.pending, start=1):
            m = self._step(m, dx, dy, ability, tick + i)
        self.tick = tick + len(self.pending)
        x, y = m.x, m.y
        if self.motion is None:                # first STATE (or after a reset): start here
            self.motion, self.prev = m, (x, y)
            return
        off_x, off_y = self.pos[0] - x, self.pos[1] - y
        self.last_error = math.hypot(off_x, off_y)
        if self.last_error > config.PREDICTION_EPSILON:
            self.corrections += 1
            if self.last_error > config.INTERP_SNAP_DISTANCE:
                self.error = (0.0, 0.0)        # a teleport (respawn): don't blend across the map
            else:
                self.error = (self.error[0] + off_x, self.error[1] + off_y)
        shift_x, shift_y = x - self.pos[0], y - self.pos[1]
        if self.prev is not None:              # keep the in-between drawing consistent
            self.prev = (self.prev[0] + shift_x, self.prev[1] + shift_y)
        self.motion = m

    def drawn_position(self, alpha: float, frame_dt: float) -> tuple[float, float] | None:
        """Where to draw me: between the last two steps (alpha 0..1 through the tick) plus the fading error."""
        if self.motion is None or self.prev is None:
            return None
        fade = math.exp(-frame_dt / config.PREDICTION_SMOOTHING)
        self.error = (self.error[0] * fade, self.error[1] * fade)
        alpha = max(0.0, min(1.0, alpha))
        x = self.prev[0] + (self.pos[0] - self.prev[0]) * alpha + self.error[0]
        y = self.prev[1] + (self.pos[1] - self.prev[1]) * alpha + self.error[1]
        return x, y
