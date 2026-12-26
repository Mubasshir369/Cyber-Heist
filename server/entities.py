"""Plain data objects of the simulation. Logic lives in game_state.py and common/physics.py."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

from common import classes, config


@dataclass
class Outgoing:
    """A message the simulation wants delivered: to one player, one team, or everyone."""

    msg_type: str
    data: dict[str, Any]
    to_player: int | None = None
    to_team: str | None = None


@dataclass
class Player:
    """One player. dx/dy/aim/fire/interact come from the last INPUT applied (taken from `inputs`)."""

    player_id: int
    name: str
    team: str | None               # None = unassigned (lobby only, until TEAM_SELECT)
    x: float
    y: float
    dx: float = 0.0
    dy: float = 0.0
    aim: float = 0.0               # radians, 0 = right, pi/2 = down (screen coordinates)
    fire: bool = False
    interact: bool = False
    ability: bool = False          # Q held (class ability)
    aim_dist: float = config.EMP_RANGE   # px to the mouse (where an EMP lands)
    ability_was: bool = False      # Q held last tick (a refused firewall is reported once per press)
    last_input_seq: int = 0        # newest INPUT received (older ones are stale)
    last_applied_seq: int = 0      # last INPUT taken from the queue: STATE.ack_input
    inputs: deque[dict[str, Any]] = field(default_factory=deque)   # waiting INPUTs, oldest first
    input_drops: int = 0           # INPUTs dropped because the queue was full (PONG dropped_inputs)
    player_class: str = config.DEFAULT_CLASS
    hp: int = config.PLAYER_MAX_HP   # set from the class on spawn
    dash_ticks: int = 0            # Ghost dash: ticks left
    ability_cooldown: int = 0      # ticks until Q works again
    stun_ticks: int = 0            # EMP stun: ticks left
    hack: float | None = None      # seconds of E held on the enemy turret (None = not hacking)
    alive: bool = True
    respawn_at: float = 0.0        # game clock time of the next respawn (when dead)
    protected_until: float = 0.0   # no damage before this game clock time
    next_fire_at: float = 0.0
    kills: int = 0
    deaths: int = 0
    carrying: int | None = None    # core_id being carried
    captures: int = 0
    returns: int = 0
    ready: bool = False            # lobby READY flag
    map_vote: str | None = None    # lobby MAP_VOTE (a map id), cleared when a match starts
    connected: bool = True         # False while the server holds the slot for a reconnect
    away_since: float = 0.0        # game clock time the connection was lost
    download: float | None = None  # seconds of download progress (None = not downloading)

    def to_dict(self, clock: float) -> dict[str, Any]:
        """The public view of this player sent in STATE."""
        return {
            "id": self.player_id, "name": self.name, "team": self.team, "class": self.player_class,
            "x": round(self.x, 1), "y": round(self.y, 1), "aim": round(self.aim, 3),
            "hp": self.hp, "max_hp": classes.max_hp(self.player_class), "alive": self.alive,
            "respawn_in": None if self.alive else round(max(0.0, self.respawn_at - clock), 1),
            "protected": self.alive and clock < self.protected_until,
            "connected": self.connected,
            "carrying": self.carrying,
            "download": (None if self.download is None
                         else round(self.download / classes.download_seconds(self.player_class), 2)),
            "dash": self.dash_ticks, "ability_cd": self.ability_cooldown, "stun": self.stun_ticks,
            "hack": None if self.hack is None else round(self.hack / config.TURRET_HACK_SECONDS, 2),
        }


CORE_VAULT = "vault"          # sitting in its team's vault, can be downloaded by enemies
CORE_CARRIED = "carried"      # carried by an enemy player
CORE_DROPPED = "dropped"      # lying on the floor where the carrier died
CORE_CAPTURED = "captured"    # delivered; reappears in its vault after CORE_RESPAWN_SECONDS


@dataclass
class Core:
    """A data core owned by `team`. Its state machine is driven by game_state.py."""

    core_id: int
    team: str
    x: float
    y: float
    state: str = CORE_VAULT
    carrier_id: int | None = None
    dropped_at: float = 0.0       # game clock time it was dropped
    respawn_at: float = 0.0       # game clock time a captured core returns

    def to_dict(self, clock: float) -> dict[str, Any]:
        return_in = None
        if self.state == CORE_DROPPED:
            return_in = round(max(0.0, self.dropped_at + config.CORE_AUTO_RETURN - clock), 1)
        return {"id": self.core_id, "team": self.team, "state": self.state,
                "x": round(self.x, 1), "y": round(self.y, 1), "carrier": self.carrier_id, "return_in": return_in}


@dataclass
class Bullet:
    """A bullet in flight. Moves in a straight line until it hits a wall or an enemy."""

    bullet_id: int
    owner_id: int
    team: str
    x: float
    y: float
    vx: float
    vy: float
    age: float = 0.0
    damage: int = config.BULLET_DAMAGE
    lifetime: float = config.BULLET_LIFETIME
    kind: str = "gun"               # "gun" (a player's shot) or "turret" (owner_id 0)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.bullet_id, "x": round(self.x, 1), "y": round(self.y, 1), "team": self.team,
                "kind": self.kind}


@dataclass
class Turret:
    """A base turret: shoots intruders; an enemy can hack it to switch it off for a while."""

    team: str
    x: float
    y: float
    aim: float = 0.0
    next_fire_at: float = 0.0       # game clock time of the next allowed shot
    disabled_until: float = 0.0     # hacked: off until this game clock time
    offline: bool = False           # True while hacked (so TURRET_ONLINE is sent once)

    def to_dict(self, clock: float) -> dict[str, Any]:
        return {"team": self.team, "x": round(self.x, 1), "y": round(self.y, 1), "aim": round(self.aim, 3),
                "disabled_for": round(max(0.0, self.disabled_until - clock), 1) if self.offline else 0.0}


@dataclass
class Emp:
    """A Hacker's EMP grenade in flight; it bursts after `ticks_left` ticks or at the first wall."""

    emp_id: int
    owner_id: int
    team: str
    x: float
    y: float
    vx: float
    vy: float
    ticks_left: int

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.emp_id, "x": round(self.x, 1), "y": round(self.y, 1), "team": self.team}


@dataclass
class Firewall:
    """An Enforcer's wall: blocks players and bullets on every tick before `until_tick`."""

    wall_id: int
    owner_id: int
    team: str
    tiles: tuple[tuple[int, int], ...]
    until_tick: int

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.wall_id, "team": self.team, "tiles": [list(t) for t in self.tiles],
                "until_tick": self.until_tick}
