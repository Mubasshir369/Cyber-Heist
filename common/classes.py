"""Class stats (Hacker, Enforcer, Ghost) derived from the numbers in common/config.py.

Used by the server to simulate and by the client to display and predict, so both always
agree. Tick counts are whole numbers so client-side replay is exact.
"""
from __future__ import annotations

from common import config

DASH, EMP, FIREWALL = "dash", "emp", "firewall"          # abilities
HACKER, ENFORCER, GHOST = "hacker", "enforcer", "ghost"  # class names (keys of config.CLASSES)


def ticks(seconds: float) -> int:
    return round(seconds * config.TICK_RATE)


DASH_TICKS = ticks(config.DASH_SECONDS)                     # 4
DASH_COOLDOWN_TICKS = ticks(config.DASH_COOLDOWN)           # 80
EMP_COOLDOWN_TICKS = ticks(config.EMP_COOLDOWN)             # 160
EMP_STUN_TICKS = ticks(config.EMP_STUN_SECONDS)             # 20
FIREWALL_TICKS = ticks(config.FIREWALL_SECONDS)             # 200
FIREWALL_COOLDOWN_TICKS = ticks(config.FIREWALL_COOLDOWN)   # 300


def is_class(value: object) -> bool:
    return isinstance(value, str) and value in config.CLASSES


def max_hp(player_class: str) -> int:
    return round(config.PLAYER_MAX_HP * config.CLASSES[player_class]["hp_mult"])


def download_seconds(player_class: str) -> float:
    """How long this class holds E to take a core (Hacker: half as long)."""
    return config.DOWNLOAD_SECONDS / config.CLASSES[player_class]["download_mult"]


def ability(player_class: str) -> str | None:
    return config.CLASSES[player_class]["ability"]


def move_speed(player_class: str, carrying: bool, dashing: bool) -> float:
    """Pixels per second for this class right now."""
    speed = config.PLAYER_SPEED * config.CLASSES[player_class]["speed_mult"]
    if carrying:
        speed *= config.CARRIER_SPEED_MULT
    if dashing:
        speed *= config.DASH_SPEED_MULT
    return speed


def can_dash(player_class: str, carrying: bool) -> bool:
    """Ghost only, and not while carrying a core unless DASH_WHILE_CARRYING."""
    return ability(player_class) == DASH and (config.DASH_WHILE_CARRYING or not carrying)


def label(player_class: str) -> str:
    return player_class.capitalize()
