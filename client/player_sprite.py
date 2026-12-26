"""How a player looks: a top-down humanoid. Client drawing only: no networking, no game rules.

Seen from above: head, shoulders/torso, two arms holding the gun along the aim, and two legs whose
feet swing while the player moves and stand still when idle. Each class has its own gear: the
Hacker a hood and a backpack, the Enforcer bulky armour and a shield, the Ghost a slim build and a cloak.

Cheap at 60 FPS with 12 players: the upper body (everything but the legs) is drawn once per
(team, class, aim angle) at 2x size, rotated and smoothed down, and cached (HUMAN_AIM_STEPS angles).
Per frame a player costs one cached blit plus four lines and four circles for the legs.
Bodies are drawn in one pass and names/HP bars in a second, so labels are never hidden under
a neighbour.

Everything attached to a player (barrel, carrier ring, core icon, name, HP bar, stun ring,
download bar) is drawn at the position the caller passes in: the predicted position for my
own player and the interpolated one for everyone else, never a raw STATE position.

Effects that need memory (hit flash, death and respawn fades, the walk cycle) are found by
comparing each player with the previous frame, so the protocol does not change.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import pygame

from common import classes, config

Color = tuple[int, int, int]
NEVER = -1e9   # "long ago" for effect timers


@dataclass
class PlayerFx:
    """What the previous frame showed for one player, and when its effects started."""

    hp: int
    alive: bool
    hit_at: float = NEVER
    died_at: float = NEVER
    spawned_at: float = NEVER
    last_pos: tuple[float, float] | None = None   # drawn position last frame (for the walk cycle)
    last_time: float = NEVER
    walk_phase: float = 0.0        # radians through the leg cycle (grows with distance walked)
    walk_amp: float = 0.0          # 0 = standing, 1 = full stride (eased in and out)
    move_angle: float | None = None   # direction of travel (legs face it; the torso faces the aim)


def blur(surface: pygame.Surface, factor: int = config.GLOW_BLUR) -> pygame.Surface:
    """A cheap blur: shrink, then smooth-scale back up. Done once at start-up, never per frame."""
    w, h = surface.get_size()
    small = pygame.transform.smoothscale(surface, (max(1, w // factor), max(1, h // factor)))
    return pygame.transform.smoothscale(small, (w, h))


def soft_glow(color: Color, radius: int, strength: float = 1.0) -> pygame.Surface:
    """A blurred disc for additive (BLEND_ADD) neon glow around something `radius` px big."""
    size = 4 * radius
    surf = pygame.Surface((size, size))
    k = config.GLOW_ALPHA / 255 * strength
    pygame.draw.circle(surf, tuple(round(c * k) for c in color), (size // 2, size // 2), radius)
    return blur(surf)


def team_color(team: str | None) -> Color:
    return config.TEAM_COLORS.get(team or "", config.COLOR_TEXT)


def shade(color: Color, amount: float) -> Color:
    """Mix `amount` of color into the background colour (0 = background, 1 = color)."""
    bg = config.COLOR_BACKGROUND
    return tuple(round(b + (c - b) * amount) for c, b in zip(color, bg))  # type: ignore[return-value]


# Body plan per class, in px of the player's own frame (x forward along the aim, y to its right):
# torso size (front-back, shoulder width), shoulder offset, head radius, arm thickness.
BUILD = {
    classes.HACKER: {"torso": (14, 28), "shoulder": 12, "head": 8, "arm": 6},
    classes.ENFORCER: {"torso": (18, 34), "shoulder": 15, "head": 9, "arm": 7},
    classes.GHOST: {"torso": (11, 22), "shoulder": 10, "head": 7, "arm": 5},
}
GUN_Y = 3                      # the gun is held a little right of centre
GUN_FROM, GUN_TO = 10, 36      # it reaches past the body like the old barrel
REACH = 44                     # px from the centre that the upper-body sprite must hold
HIP, STANCE = 5, 10            # legs: hip and foot distance from the centre line
FOOT_REST = (5, 1)             # standing: left foot a little ahead of the right (px forward)


class Pen:
    """Draws in the player's own frame (x forward, y to its right) on a supersampled sprite,
    every part filled and outlined in the team colour."""

    def __init__(self, surf: pygame.Surface, scale: int, outline: float) -> None:
        self.surf, self.k, self.o = surf, scale, outline
        self.c = surf.get_width() / 2

    def pt(self, x: float, y: float) -> tuple[float, float]:
        return self.c + x * self.k, self.c + y * self.k

    def circle(self, fill: tuple, rim: Color, x: float, y: float, r: float) -> None:
        pygame.draw.circle(self.surf, rim, self.pt(x, y), (r + self.o) * self.k)
        pygame.draw.circle(self.surf, fill, self.pt(x, y), r * self.k)

    def ellipse(self, fill: tuple, rim: Color, x: float, y: float, length: float, width: float) -> None:
        rect = pygame.Rect(0, 0, round(length * self.k), round(width * self.k))
        rect.center = (round(self.pt(x, y)[0]), round(self.pt(x, y)[1]))
        pygame.draw.ellipse(self.surf, rim, rect.inflate(round(2 * self.o * self.k), round(2 * self.o * self.k)))
        pygame.draw.ellipse(self.surf, fill, rect)

    def limb(self, fill: tuple, rim: Color, a: tuple[float, float], b: tuple[float, float], width: float) -> None:
        """A thick line with round ends (arms, gun, antenna)."""
        for color, w in ((rim, width + 2 * self.o), (fill, width)):
            pygame.draw.line(self.surf, color, self.pt(*a), self.pt(*b), max(1, round(w * self.k)))
            for end in (a, b):
                pygame.draw.circle(self.surf, color, self.pt(*end), w * self.k / 2)

    def poly(self, fill: tuple, rim: Color, points: list[tuple[float, float]]) -> None:
        pts = [self.pt(x, y) for x, y in points]
        pygame.draw.polygon(self.surf, fill, pts)
        pygame.draw.polygon(self.surf, rim, pts, max(1, round(self.o * self.k)))

    def stroke(self, color: Color, a: tuple[float, float], b: tuple[float, float], width: float) -> None:
        """A plain line with no outline (visors, stripes)."""
        pygame.draw.line(self.surf, color, self.pt(*a), self.pt(*b), max(1, round(width * self.k)))


def draw_upper_body(pen: Pen, team: str | None, player_class: str) -> None:
    """Everything above the legs, facing +x: class gear, arms, torso, gun, hands, head."""
    color = team_color(team)
    body, dark, light = shade(color, config.PLAYER_BODY_SHADE), shade(color, 0.18), shade(color, 0.75)
    b = BUILD.get(player_class, BUILD[classes.HACKER])
    sh, length, width = b["shoulder"], *b["torso"]
    if player_class == classes.GHOST:       # cloak flowing behind the shoulders
        pen.poly((*dark, 200), color, [(-2, -sh - 3), (-19, -sh - 1), (-26, 0), (-19, sh + 1), (-2, sh + 3)])
    if player_class == classes.HACKER:      # backpack with a status strip and an antenna
        pen.limb(config.COLOR_BOOT, color, (-14, -6), (-21, -12), 1.5)
        pen.poly(dark, color, [(-17, -9), (-6, -9), (-6, 9), (-17, 9)])
        pen.stroke(config.COLOR_VISOR, (-14, -5), (-14, 5), 2)
    hand_gun, hand_support = (13, GUN_Y + 1), (23, GUN_Y - 1)
    pen.limb(body, color, (0, sh), hand_gun, b["arm"])          # right arm to the grip
    pen.limb(body, color, (0, -sh), hand_support, b["arm"])     # left arm under the barrel
    pen.ellipse(body, color, -1, 0, length, width)              # shoulders / torso
    if player_class == classes.ENFORCER:    # armour plates on both shoulders
        for side in (-1, 1):
            pen.circle(light, color, -1, side * (sh + 1), 6)
    pen.limb(config.COLOR_BARREL, config.COLOR_BOOT, (GUN_FROM, GUN_Y), (GUN_TO, GUN_Y), 5)
    pen.stroke(color, (GUN_FROM + 3, GUN_Y), (GUN_TO - 2, GUN_Y), 1.5)   # team stripe on the gun
    for x, y in (hand_gun, hand_support):
        pen.circle(light, color, x, y, 3)
    if player_class == classes.ENFORCER:    # riot shield strapped to the left forearm
        pen.poly(dark, color, [(12, -sh - 10), (18, -sh - 8), (18, -sh + 5), (12, -sh + 3)])
        pen.stroke(light, (15, -sh - 7), (15, -sh + 2), 1.5)
    _draw_head(pen, player_class, b["head"], color, body, dark)


def _draw_head(pen: Pen, player_class: str, r: float, color: Color, body: Color, dark: Color) -> None:
    if player_class == classes.HACKER:      # hood: a point hanging down the back
        pen.poly(dark, color, [(2, -r), (-r - 6, 0), (2, r)])
        pen.circle(dark, color, 0, 0, r)
        pen.stroke(config.COLOR_VISOR, (r - 2, -r / 2), (r - 2, r / 2), 2)
    elif player_class == classes.ENFORCER:  # helmet with a crest and a wide visor
        pen.circle(body, color, 0, 0, r)
        pen.stroke(color, (-r + 2, 0), (r - 3, 0), 3)
        pen.stroke(config.COLOR_VISOR, (r - 2, -r + 3), (r - 2, r - 3), 3)
    else:                                   # ghost: small masked head
        pen.circle(dark, color, 0, 0, r)
        pen.stroke(config.COLOR_VISOR, (r - 2, -r + 2), (r - 2, r - 2), 1.5)


class PlayerPainter:
    """Draws players with cached sprites plus a few cheap per-frame overlays."""

    def __init__(self) -> None:
        self.font = pygame.font.Font(None, config.NAME_FONT_SIZE)
        self.radius = config.PLAYER_RADIUS
        self.bodies: dict[tuple[str | None, str, int], pygame.Surface] = {}   # (team, class, aim step)
        self.flashes: dict[tuple[str | None, str, int], pygame.Surface] = {}  # white silhouettes of those
        self.labels: dict[str, pygame.Surface] = {}
        self.glow = self._glow()
        self.neon = {team: soft_glow(team_color(team), self.radius + 4) for team in (*config.TEAMS, None)}
        self.fx: dict[int, PlayerFx] = {}

    # ---- cached sprites ------------------------------------------------------------------------
    def _glow(self) -> pygame.Surface:
        """A soft disc behind a carrier: a few rings of rising alpha."""
        r = config.CARRIER_RING_RADIUS + 6
        surf = pygame.Surface((2 * r, 2 * r), pygame.SRCALPHA)
        steps = 6
        for i in range(steps):
            pygame.draw.circle(surf, (*config.COLOR_CORE, 18 + 14 * i), (r, r), r - i * (r - self.radius) // steps)
        return surf

    @staticmethod
    def aim_step(aim: float) -> int:
        """The cached rotation nearest to this aim angle."""
        steps = config.HUMAN_AIM_STEPS
        return round(aim / math.tau * steps) % steps

    def body(self, team: str | None, player_class: str, step: int) -> pygame.Surface:
        """Upper body facing aim step `step`: drawn at 2x, rotated and smoothed down, then cached."""
        key = (team, player_class, step)
        if key not in self.bodies:
            k = config.HUMAN_SUPERSAMPLE
            surf = pygame.Surface((2 * REACH * k, 2 * REACH * k), pygame.SRCALPHA)
            rim = config.ENFORCER_OUTLINE_WIDTH if player_class == classes.ENFORCER else config.PLAYER_OUTLINE_WIDTH
            draw_upper_body(Pen(surf, k, rim), team, player_class)
            degrees = -math.degrees(step * math.tau / config.HUMAN_AIM_STEPS)   # screen y points down
            self.bodies[key] = pygame.transform.rotozoom(surf, degrees, 1 / k)
        return self.bodies[key]

    def flash_of(self, team: str | None, player_class: str, step: int) -> pygame.Surface:
        """The same silhouette in white, for the hit flash."""
        key = (team, player_class, step)
        if key not in self.flashes:
            white = self.body(team, player_class, step).copy()
            white.fill((255, 255, 255), special_flags=pygame.BLEND_RGB_MAX)   # keeps the alpha (the shape)
            self.flashes[key] = white
        return self.flashes[key]

    def label(self, name: str) -> pygame.Surface:
        """The name with a 1 px dark shadow, so it reads on any floor colour."""
        if name not in self.labels:
            text = self.font.render(name, True, config.COLOR_TEXT)
            shadow = self.font.render(name, True, (0, 0, 0))
            surf = pygame.Surface((text.get_width() + 1, text.get_height() + 1), pygame.SRCALPHA)
            surf.blit(shadow, (1, 1))
            surf.blit(text, (0, 0))
            self.labels[name] = surf
        return self.labels[name]

    # ---- effect memory --------------------------------------------------------------------------
    def update(self, players: list[dict[str, Any]], now: float) -> list[tuple[dict[str, Any], int]]:
        """Compare with the last frame: HP dropped -> flash; died -> fade out; respawned -> fade in.

        Returns the hits seen this frame as (player, damage), for damage numbers and screen shake."""
        seen = set()
        hits = []
        for p in players:
            seen.add(p["id"])
            fx = self.fx.get(p["id"])
            if fx is None:
                self.fx[p["id"]] = PlayerFx(p["hp"], p["alive"])
                continue
            if fx.alive and p["hp"] < fx.hp:
                hits.append((p, fx.hp - p["hp"]))
                if p["alive"]:
                    fx.hit_at = now
            if fx.alive and not p["alive"]:
                fx.died_at = now
            elif not fx.alive and p["alive"]:
                fx.spawned_at = now
            fx.hp, fx.alive = p["hp"], p["alive"]
        for pid in list(self.fx):
            if pid not in seen:
                del self.fx[pid]
        return hits

    # ---- drawing --------------------------------------------------------------------------------
    def draw_body(self, screen: pygame.Surface, p: dict[str, Any], pos: tuple[int, int], is_me: bool,
                  now: float) -> None:
        """Pass 1: glow, barrel, body, flash and rings."""
        fx = self.fx.get(p["id"]) or PlayerFx(p["hp"], p["alive"])
        r = self.radius
        player_class = p.get("class", config.DEFAULT_CLASS)
        step = self.aim_step(p["aim"])
        sprite = self.body(p["team"], player_class, step)
        self._walk(fx, pos, now)
        if not p["alive"]:
            fade = 1.0 - (now - fx.died_at) / config.DEATH_FADE_SECONDS
            if fade > 0:
                self._blit_alpha(screen, sprite, pos, fade)
            else:   # a faint marker where they died
                pygame.draw.circle(screen, config.COLOR_DEAD, pos, r, 2)
            return
        appear = min(1.0, (now - fx.spawned_at) / config.SPAWN_FADE_SECONDS)
        if p["carrying"] is not None:
            pulse = 0.5 + 0.5 * math.sin(math.tau * config.CARRIER_PULSE_HZ * now)
            low, high = config.CARRIER_GLOW_ALPHA
            self.glow.set_alpha(round(low + (high - low) * pulse))
            screen.blit(self.glow, self.glow.get_rect(center=pos))
            pygame.draw.circle(screen, config.COLOR_CORE, pos, round(config.CARRIER_RING_RADIUS + 3 * pulse), 3)
        if appear >= 1.0:   # legs and halo show once the body is fully there
            neon = self.neon.get(p["team"], self.neon[None])
            screen.blit(neon, neon.get_rect(center=pos), special_flags=pygame.BLEND_ADD)   # neon halo
            self._draw_legs(screen, p, pos, fx)
            screen.blit(sprite, sprite.get_rect(center=pos))
        else:
            self._blit_alpha(screen, sprite, pos, appear)
        flash = 1.0 - (now - fx.hit_at) / config.HIT_FLASH_SECONDS
        if flash > 0:
            self._blit_alpha(screen, self.flash_of(p["team"], player_class, step), pos, 0.8 * flash)
        if is_me:
            pygame.draw.circle(screen, config.COLOR_SELF_RING, pos, r + 4, 1)
        if p["protected"]:
            pygame.draw.circle(screen, config.COLOR_SHIELD, pos, r + 8, 1)
        if p.get("stun"):   # EMP: a crackling yellow ring
            for i in range(0, 360, 45):
                a = math.radians(i + (p["stun"] * 23) % 45)
                pygame.draw.line(screen, config.COLOR_STUN,
                                 (pos[0] + math.cos(a) * (r + 3), pos[1] + math.sin(a) * (r + 3)),
                                 (pos[0] + math.cos(a) * (r + 10), pos[1] + math.sin(a) * (r + 10)), 2)

    def draw_overlay(self, screen: pygame.Surface, p: dict[str, Any], pos: tuple[int, int],
                     core_team: str | None) -> None:
        """Pass 2 (above every body): HP bar and name over the head, core icon on a carrier, download bar."""
        if not p["alive"]:
            return
        bar = pygame.Rect(0, 0, config.HP_BAR_WIDTH, config.HP_BAR_HEIGHT)
        bar.midbottom = (pos[0], pos[1] - self.radius - 5)
        fraction = max(0.0, min(1.0, p["hp"] / max(1, p["max_hp"])))
        color = config.COLOR_HP if fraction > 0.5 else config.COLOR_HP_MID if fraction > 0.25 else config.COLOR_HP_LOW
        pygame.draw.rect(screen, config.COLOR_HP_BACK, bar)
        pygame.draw.rect(screen, color, (bar.x, bar.y, round(bar.w * fraction), bar.h))
        name = self.label(p["name"])
        name_rect = name.get_rect(midbottom=(pos[0], bar.top - 1))
        screen.blit(name, name_rect)
        if p["carrying"] is not None and core_team is not None:
            draw_diamond(screen, (name_rect.centerx, name_rect.top - config.CORE_RADIUS - 2), core_team)
        if p.get("hack") is not None:   # hacking the enemy turret
            bar = pygame.Rect(0, 0, config.PROGRESS_BAR_WIDTH, config.PROGRESS_BAR_HEIGHT)
            bar.midtop = (pos[0], pos[1] + self.radius + 8)
            pygame.draw.rect(screen, config.COLOR_PROGRESS_BACK, bar)
            pygame.draw.rect(screen, config.COLOR_HACK, (bar.x, bar.y, round(bar.w * min(p["hack"], 1.0)), bar.h))
        if p["download"] is not None:
            progress = pygame.Rect(0, 0, config.PROGRESS_BAR_WIDTH, config.PROGRESS_BAR_HEIGHT)
            progress.midtop = (pos[0], pos[1] + self.radius + 8)
            pygame.draw.rect(screen, config.COLOR_PROGRESS_BACK, progress)
            pygame.draw.rect(screen, config.COLOR_PROGRESS,
                             (progress.x, progress.y, round(progress.w * min(p["download"], 1.0)), progress.h))

    @staticmethod
    def _walk(fx: PlayerFx, pos: tuple[int, int], now: float) -> None:
        """Advance the leg cycle by the distance moved since last frame; ease the swing in or out."""
        if fx.last_pos is not None and now > fx.last_time:
            dt = now - fx.last_time
            dx, dy = pos[0] - fx.last_pos[0], pos[1] - fx.last_pos[1]
            dist = math.hypot(dx, dy)
            if dist < config.INTERP_SNAP_DISTANCE:          # a respawn jump is not a step
                moving = dist / dt > config.HUMAN_IDLE_SPEED
                if moving:
                    fx.move_angle = math.atan2(dy, dx)
                    fx.walk_phase = (fx.walk_phase + math.tau * dist / config.HUMAN_STRIDE) % math.tau
                target = 1.0 if moving else 0.0
                fx.walk_amp += (target - fx.walk_amp) * min(1.0, dt * config.HUMAN_WALK_BLEND)
        fx.last_pos, fx.last_time = pos, now

    def _draw_legs(self, screen: pygame.Surface, p: dict[str, Any], pos: tuple[int, int], fx: PlayerFx) -> None:
        """Two legs under the torso, facing the way the player walks; the feet swing in turn."""
        angle = fx.move_angle if fx.walk_amp > 0.05 and fx.move_angle is not None else p["aim"]
        fx_, fy_ = math.cos(angle), math.sin(angle)     # forward
        rx, ry = -fy_, fx_                              # to the right
        swing = config.HUMAN_FOOT_SWING * fx.walk_amp * math.sin(fx.walk_phase)
        color = team_color(p["team"])
        for side, ahead in ((-1, FOOT_REST[0] + swing), (1, FOOT_REST[1] - swing)):
            hip = (pos[0] + rx * side * HIP, pos[1] + ry * side * HIP)
            foot = (pos[0] + rx * side * STANCE + fx_ * ahead, pos[1] + ry * side * STANCE + fy_ * ahead)
            pygame.draw.line(screen, color, hip, foot, 7)
            pygame.draw.line(screen, config.COLOR_BOOT, hip, foot, 4)
            pygame.draw.circle(screen, color, foot, 5)
            pygame.draw.circle(screen, config.COLOR_BOOT, foot, 4)

    @staticmethod
    def _blit_alpha(screen: pygame.Surface, sprite: pygame.Surface, pos: tuple[int, int], alpha: float) -> None:
        sprite.set_alpha(round(255 * max(0.0, min(1.0, alpha))))
        screen.blit(sprite, sprite.get_rect(center=pos))
        sprite.set_alpha(255)   # the sprite is shared: leave it opaque


def draw_diamond(screen: pygame.Surface, pos: tuple[float, float], team: str) -> None:
    """A data core: a diamond in its owner's colour with a bright outline."""
    x, y, s = pos[0], pos[1], config.CORE_RADIUS
    points = [(x, y - s), (x + s, y), (x, y + s), (x - s, y)]
    pygame.draw.polygon(screen, team_color(team), points)
    pygame.draw.polygon(screen, config.COLOR_CORE, points, 2)
