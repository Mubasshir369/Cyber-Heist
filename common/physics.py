"""Pure geometry shared by server and client: wall collision, player movement, bullet hits.

The server uses it to simulate; the client uses player_step() for prediction, so both
compute exactly the same movement from the same input (the server still decides).
No game state and no networking here, so every function is easy to unit-test.
Players collide with walls as a square of half-size PLAYER_RADIUS: simple to
explain, and it slides cleanly along tile edges.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from common import classes, config
from common.map_data import GameMap


Tile = tuple[int, int]
NO_TILES: frozenset[Tile] = frozenset()


def box_tiles(game_map: GameMap, x: float, y: float, half: float) -> list[Tile]:
    """Every tile the square centred on (x, y) with the given half-size overlaps."""
    t = game_map.tile
    eps = config.COLLISION_EPSILON
    first_col, last_col = int((x - half) // t), int((x + half - eps) // t)
    first_row, last_row = int((y - half) // t), int((y + half - eps) // t)
    return [(c, r) for r in range(first_row, last_row + 1) for c in range(first_col, last_col + 1)]


def box_hits_wall(game_map: GameMap, x: float, y: float, half: float, blocked: frozenset[Tile] = NO_TILES) -> bool:
    """Does the square centred on (x, y) with the given half-size overlap a wall tile or a `blocked` tile?

    `blocked` holds the tiles of firewalls active this tick (server and client pass the same set).
    """
    t = game_map.tile
    eps = config.COLLISION_EPSILON
    first_col, last_col = int((x - half) // t), int((x + half - eps) // t)
    first_row, last_row = int((y - half) // t), int((y + half - eps) // t)
    return any(game_map.is_solid_tile(c, r) or (c, r) in blocked
               for r in range(first_row, last_row + 1)
               for c in range(first_col, last_col + 1))


def _move_axis(game_map: GameMap, x: float, y: float, delta: float, half: float, axis: int,
               blocked: frozenset[Tile]) -> float:
    """Move along one axis (0 = x, 1 = y). If that hits a wall, stop flush against it."""
    start = x if axis == 0 else y
    target = start + delta
    nx, ny = (target, y) if axis == 0 else (x, target)
    if not box_hits_wall(game_map, nx, ny, half, blocked):
        return target
    t, eps = game_map.tile, config.COLLISION_EPSILON
    if delta > 0:   # leading edge entered tile index k: stop at that tile's near edge
        snapped = ((target + half) // t) * t - half - eps
    else:
        snapped = ((target - half) // t + 1) * t + half + eps
    sx, sy = (snapped, y) if axis == 0 else (x, snapped)
    if box_hits_wall(game_map, sx, sy, half, blocked):
        return start  # can't resolve cleanly (e.g. corner case): just don't move on this axis
    return snapped


def move_with_collision(game_map: GameMap, x: float, y: float, dx: float, dy: float,
                        half: float = config.PLAYER_RADIUS, blocked: frozenset[Tile] = NO_TILES) -> tuple[float, float]:
    """Move by (dx, dy) pixels, X first then Y, so a player slides along walls.

    Works as long as one step is shorter than a tile (260 px/s / 20 Hz = 13 px).
    """
    x = _move_axis(game_map, x, y, dx, half, 0, blocked)
    y = _move_axis(game_map, x, y, dy, half, 1, blocked)
    return x, y


def normalise_direction(dx: float, dy: float) -> tuple[float, float]:
    """Clamp an INPUT direction to [-1, 1] and make diagonals no faster than straight moves."""
    dx, dy = max(-1.0, min(1.0, dx)), max(-1.0, min(1.0, dy))
    length = math.hypot(dx, dy)
    if length > 1.0:
        dx, dy = dx / length, dy / length
    return dx, dy


@dataclass
class Motion:
    """Everything that decides where a player is after the next tick (besides the input)."""

    x: float
    y: float
    dash_ticks: int = 0          # ticks of dash still to go
    ability_cooldown: int = 0    # ticks until Q works again
    stun_ticks: int = 0          # EMP stun: ticks of standing still left


def step_motion(game_map: GameMap, m: Motion, dx: float, dy: float, ability: bool, player_class: str,
                carrying: bool, dt: float = config.TICK_INTERVAL, blocked: frozenset[Tile] = NO_TILES) -> Motion:
    """One tick of movement for a normalised direction, including the Ghost dash and EMP stun.

    `blocked` = firewall tiles active on this tick.

    The server runs this for every player every tick; the client runs the very same function
    to predict its own player, which is why it must stay free of game state and randomness.
    """
    cooldown = max(0, m.ability_cooldown - 1)
    dash_ticks = m.dash_ticks
    if m.stun_ticks > 0:         # stunned: stand still this tick
        return Motion(m.x, m.y, max(0, dash_ticks - 1), cooldown, m.stun_ticks - 1)
    moving = dx != 0.0 or dy != 0.0
    if dash_ticks == 0 and ability and moving and cooldown == 0 and classes.can_dash(player_class, carrying):
        dash_ticks, cooldown = classes.DASH_TICKS, classes.DASH_COOLDOWN_TICKS
    speed = classes.move_speed(player_class, carrying, dashing=dash_ticks > 0)
    x, y = move_with_collision(game_map, m.x, m.y, dx * speed * dt, dy * speed * dt, blocked=blocked)
    return Motion(x, y, max(0, dash_ticks - 1), cooldown, 0)


def facing(aim: float) -> tuple[int, int]:
    """The aim rounded to right (1, 0), down (0, 1), left (-1, 0) or up (0, -1)."""
    cx, cy = math.cos(aim), math.sin(aim)
    if abs(cx) >= abs(cy):
        return (1 if cx >= 0 else -1), 0
    return 0, (1 if cy >= 0 else -1)


def firewall_tiles(game_map: GameMap, x: float, y: float, aim: float) -> list[Tile]:
    """The tiles a firewall would cover: FIREWALL_LENGTH tiles across the facing direction,
    centred on the tile FIREWALL_DISTANCE px in front of (x, y)."""
    fx, fy = facing(aim)
    t = game_map.tile
    col = int((x + fx * config.FIREWALL_DISTANCE) // t)
    row = int((y + fy * config.FIREWALL_DISTANCE) // t)
    half = config.FIREWALL_LENGTH // 2
    if fx != 0:   # facing left/right: the wall runs up-down
        return [(col, row + i) for i in range(-half, half + 1)]
    return [(col + i, row) for i in range(-half, half + 1)]


def emp_target(x: float, y: float, aim: float, aim_dist: float) -> tuple[float, float]:
    """Where an EMP thrown from (x, y) lands: toward the mouse, between EMP_MIN_RANGE and EMP_RANGE away."""
    dist = max(config.EMP_MIN_RANGE, min(config.EMP_RANGE, aim_dist))
    return x + math.cos(aim) * dist, y + math.sin(aim) * dist


def segment_circle_t(x1: float, y1: float, x2: float, y2: float,
                     cx: float, cy: float, radius: float) -> float | None:
    """Where along the segment (t from 0 to 1) does it first touch the circle? None if never.

    A bullet moves 45 px per tick, more than a player's width, so testing only
    its end point could skip right past a player. Testing the whole segment cannot.
    Solves |P1 + t*(P2 - P1) - C|^2 = r^2 for the smallest t (a quadratic in t).
    """
    dx, dy = x2 - x1, y2 - y1
    fx, fy = x1 - cx, y1 - cy
    c = fx * fx + fy * fy - radius * radius
    if c <= 0:
        return 0.0  # the segment starts inside the circle
    a = dx * dx + dy * dy
    if a == 0:
        return None  # zero-length segment outside the circle
    b = 2 * (fx * dx + fy * dy)
    discriminant = b * b - 4 * a * c
    if discriminant < 0:
        return None  # the line misses the circle
    t = (-b - math.sqrt(discriminant)) / (2 * a)
    return t if 0 <= t <= 1 else None


def segment_wall_t(game_map: GameMap, x1: float, y1: float, x2: float, y2: float,
                   step: float = config.BULLET_WALL_STEP, blocked: frozenset[Tile] = NO_TILES) -> float | None:
    """First t (0..1) along the segment that is inside a wall or firewall, sampled every `step` px; None if clear."""
    samples = max(1, math.ceil(math.hypot(x2 - x1, y2 - y1) / step))
    for i in range(1, samples + 1):
        t = i / samples
        x, y = x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
        if game_map.is_solid_at(x, y) or (int(x // game_map.tile), int(y // game_map.tile)) in blocked:
            return t
    return None
