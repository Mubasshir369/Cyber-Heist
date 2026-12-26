"""World drawing (map, cores, players, bullets) for the pygame client. No networking here."""
from __future__ import annotations

import math
import random
import time
from typing import Any

import pygame

from client.minimap import Minimap
from client.player_sprite import PlayerPainter, blur, draw_diamond, soft_glow, team_color
from common import config
from common.map_data import GameMap


class WorldRenderer:
    """Draws the world from STATE snapshots, offset by the camera."""

    def __init__(self, game_map: GameMap) -> None:
        self.map = game_map
        self.font = pygame.font.Font(None, config.FONT_SIZE + 6)
        self.map_surface = self._prerender_map()  # map walls never change, so draw them once
        self.bursts: list[tuple[float, float, float, float]] = []   # EMP rings: x, y, radius, start time
        self.painter = PlayerPainter()            # player sprites and their effects
        self.fog = pygame.Surface((config.SCREEN_WIDTH, config.SCREEN_HEIGHT), pygame.SRCALPHA)
        self.minimap = Minimap(game_map)
        self.bullet_glow = {(team, kind): soft_glow(team_color(team), size)
                            for team in (*config.TEAMS, None)
                            for kind, size in (("gun", config.BULLET_RADIUS + 2),
                                               ("turret", config.TURRET_SHOT_DRAW_RADIUS + 3))}
        self.floaters: list[tuple[float, float, str, tuple[int, int, int], float]] = []   # damage numbers
        self.shake_until = 0.0
        self.shake_rng = random.Random()
        self.last_hits: list[tuple[dict[str, Any], int]] = []   # hits seen in the last draw (for sounds)

    def _prerender_map(self) -> pygame.Surface:
        surface = pygame.Surface((self.map.width, self.map.height))
        surface.fill(config.COLOR_BACKGROUND)
        t = self.map.tile
        for x in range(0, self.map.width, config.GRID_SIZE):
            pygame.draw.line(surface, config.COLOR_GRID, (x, 0), (x, self.map.height))
        for y in range(0, self.map.height, config.GRID_SIZE):
            pygame.draw.line(surface, config.COLOR_GRID, (0, y), (self.map.width, y))
        for team in config.TEAMS:
            for c, r in self.map.base_tiles(team):
                pygame.draw.rect(surface, config.BASE_FLOOR_COLORS[team], (c * t, r * t, t, t))
            tx, ty = self.map.terminal(team)
            pygame.draw.circle(surface, config.COLOR_TERMINAL, (round(tx), round(ty)), t // 2, 3)
        for c, r in self.map.solid:
            pygame.draw.rect(surface, config.COLOR_WALL, (c * t, r * t, t, t))
        # neon: bright wall edges on their own layer, blurred into a glow and added on top (once)
        edges = pygame.Surface((self.map.width, self.map.height))
        for c, r in self.map.solid:
            pygame.draw.rect(edges, config.COLOR_WALL_EDGE, (c * t, r * t, t, t), 3)
        for team in config.TEAMS:
            tx, ty = self.map.terminal(team)
            pygame.draw.circle(edges, config.COLOR_TERMINAL, (round(tx), round(ty)), t // 2, 3)
        surface.blit(blur(edges), (0, 0), special_flags=pygame.BLEND_ADD)
        for c, r in self.map.solid:
            pygame.draw.rect(surface, config.COLOR_WALL_EDGE, (c * t, r * t, t, t), 1)
        return surface

    def camera_for(self, focus: tuple[float, float]) -> tuple[float, float]:
        """Top-left world coordinate of the screen, centred on focus and kept inside the map."""
        cam_x = min(max(focus[0] - config.SCREEN_WIDTH / 2, 0), max(self.map.width - config.SCREEN_WIDTH, 0))
        cam_y = min(max(focus[1] - config.SCREEN_HEIGHT / 2, 0), max(self.map.height - config.SCREEN_HEIGHT, 0))
        return cam_x, cam_y

    def add_burst(self, x: float, y: float, radius: float, now: float) -> None:
        """An EMP went off: show a fading ring for EMP_DRAW_SECONDS."""
        self.bursts.append((x, y, radius, now))

    def draw(self, screen: pygame.Surface, cam: tuple[float, float], state: dict[str, Any] | None,
             my_id: int, walls: list[dict[str, Any]] | None = None) -> None:
        """Draw the visible part of the map and everything in the snapshot.

        `walls` come from the newest STATE (not the 100 ms old one), so a firewall is drawn
        as soon as it blocks my predicted player.
        """
        now = time.monotonic()
        cam = self._shaken(cam, now)       # drawing only: the caller's camera (used for aim) is unchanged
        screen.fill(config.COLOR_BACKGROUND)
        view = pygame.Rect(round(cam[0]), round(cam[1]), config.SCREEN_WIDTH, config.SCREEN_HEIGHT)
        screen.blit(self.map_surface, (0, 0), view)
        for wall in walls or []:
            self._draw_firewall(screen, wall, cam)
        self._draw_bursts(screen, cam)
        if state is None:
            return
        for emp in state.get("emps", []):
            pos = (round(emp["x"] - cam[0]), round(emp["y"] - cam[1]))
            pygame.draw.circle(screen, config.COLOR_EMP, pos, config.BULLET_RADIUS + 3)
            pygame.draw.circle(screen, config.TEAM_COLORS.get(emp["team"], config.COLOR_TEXT), pos,
                               config.BULLET_RADIUS + 3, 2)
        self._draw_cores(screen, state["cores"], cam)
        my_team = next((p["team"] for p in state["players"] if p["id"] == my_id), None)
        for turret in state.get("turrets", []):
            self._draw_turret(screen, turret, cam, enemy=turret["team"] != my_team)
        for bullet in state["bullets"]:
            pos = (round(bullet["x"] - cam[0]), round(bullet["y"] - cam[1]))
            glow = self.bullet_glow[(bullet["team"] if bullet["team"] in config.TEAMS else None,
                                     "turret" if bullet.get("kind") == "turret" else "gun")]
            screen.blit(glow, glow.get_rect(center=pos), special_flags=pygame.BLEND_ADD)
            if bullet.get("kind") == "turret":   # slow and dodgeable: big, with a bright core
                pygame.draw.circle(screen, team_color(bullet["team"]), pos, config.TURRET_SHOT_DRAW_RADIUS)
                pygame.draw.circle(screen, config.COLOR_SELF_RING, pos, config.TURRET_SHOT_DRAW_RADIUS // 2)
            else:
                pygame.draw.circle(screen, team_color(bullet["team"]), pos, config.BULLET_RADIUS)
        present = [p for p in state["players"] if p.get("connected", True)]  # hide players who dropped
        self.last_hits = self.painter.update(present, now)
        for player, amount in self.last_hits:
            mine = player["id"] == my_id
            self.floaters.append((player["x"], player["y"] - config.PLAYER_RADIUS, f"-{amount}",
                                  config.COLOR_DAMAGE_ME if mine else config.COLOR_DAMAGE, now))
            if mine:
                self.shake_until = now + config.SHAKE_SECONDS
        core_team = {c["id"]: c["team"] for c in state["cores"]}
        # Everything attached to a player uses that player's drawn position (predicted for me,
        # interpolated for the others): the same `pos` for the body and every overlay.
        drawn = [(p, (round(p["x"] - cam[0]), round(p["y"] - cam[1]))) for p in present]
        for player, pos in drawn:          # pass 1: bodies (and carrier rings, under the labels)
            self.painter.draw_body(screen, player, pos, player["id"] == my_id, now)
        for player, pos in drawn:          # pass 2: names, HP bars, core icons, download bars
            self.painter.draw_overlay(screen, player, pos, core_team.get(player["carrying"]))
        self._draw_floaters(screen, cam, now)
        self._draw_fog(screen, present, my_id, cam)
        for player in present:
            if player["carrying"] is not None:
                self._draw_edge_arrow(screen, player, cam)
        self.minimap.draw(screen, state, my_id, cam)

    def _shaken(self, cam: tuple[float, float], now: float) -> tuple[float, float]:
        """A small random camera offset that fades out over SHAKE_SECONDS after I'm hit."""
        left = self.shake_until - now
        if left <= 0:
            return cam
        amp = config.SHAKE_PIXELS * left / config.SHAKE_SECONDS
        return cam[0] + self.shake_rng.uniform(-amp, amp), cam[1] + self.shake_rng.uniform(-amp, amp)

    def _draw_floaters(self, screen: pygame.Surface, cam: tuple[float, float], now: float) -> None:
        """Damage numbers: rise and fade where the hit happened."""
        self.floaters = [f for f in self.floaters if now - f[4] < config.DAMAGE_NUMBER_SECONDS]
        for x, y, text, color, start in self.floaters:
            age = (now - start) / config.DAMAGE_NUMBER_SECONDS
            label = self.font.render(text, True, color)
            label.set_alpha(round(255 * (1 - age)))
            screen.blit(label, label.get_rect(midbottom=(round(x - cam[0]),
                                                         round(y - cam[1] - 24 - config.DAMAGE_NUMBER_RISE * age))))

    def _draw_turret(self, screen: pygame.Surface, turret: dict[str, Any], cam: tuple[float, float],
                     enemy: bool) -> None:
        """Base pad, team rim and barrel; grey with a countdown while hacked. The enemy's turret shows
        its hack circle, so you know where to stand."""
        pos = (round(turret["x"] - cam[0]), round(turret["y"] - cam[1]))
        r = config.TURRET_RADIUS
        off = turret["disabled_for"] > 0
        color = config.COLOR_TURRET_OFF if off else team_color(turret["team"])
        if enemy and not off:
            pygame.draw.circle(screen, config.COLOR_HACK, pos, round(config.TURRET_HACK_RADIUS), 1)
        end = (pos[0] + math.cos(turret["aim"]) * (r + 10), pos[1] + math.sin(turret["aim"]) * (r + 10))
        pygame.draw.line(screen, config.COLOR_BARREL, pos, end, 8)
        pygame.draw.rect(screen, config.COLOR_TURRET_BASE, (pos[0] - r, pos[1] - r, 2 * r, 2 * r), border_radius=5)
        pygame.draw.rect(screen, color, (pos[0] - r, pos[1] - r, 2 * r, 2 * r), 3, border_radius=5)
        pygame.draw.circle(screen, color, pos, r // 2)
        if off:
            label = self.font.render(f"OFF {turret['disabled_for']:.0f}", True, config.COLOR_TURRET_OFF)
            screen.blit(label, label.get_rect(midtop=(pos[0], pos[1] + r + 3)))

    def _draw_fog(self, screen: pygame.Surface, players: list[dict[str, Any]], my_id: int,
                  cam: tuple[float, float]) -> None:
        """Shade everything outside my team's vision circles. Only a hint for the eye: the server
        already left out every enemy we can't see."""
        me = next((p for p in players if p["id"] == my_id), None)
        if me is None:
            return
        self.fog.fill((0, 0, 0, config.FOG_SHADE_ALPHA))
        for p in players:
            if p["team"] == me["team"] and p["alive"]:
                pos = (round(p["x"] - cam[0]), round(p["y"] - cam[1]))
                pygame.draw.circle(self.fog, (0, 0, 0, 0), pos, round(config.VISION_RANGE))   # cut a clear hole
        screen.blit(self.fog, (0, 0))

    def _draw_firewall(self, screen: pygame.Surface, wall: dict[str, Any], cam: tuple[float, float]) -> None:
        """Team-coloured glowing tiles."""
        color = config.TEAM_COLORS.get(wall["team"], config.COLOR_TEXT)
        t = self.map.tile
        for col, row in wall["tiles"]:
            rect = pygame.Rect(round(col * t - cam[0]), round(row * t - cam[1]), t, t)
            glow = pygame.Surface(rect.size, pygame.SRCALPHA)
            glow.fill((*color, 110))
            screen.blit(glow, rect)
            pygame.draw.rect(screen, color, rect, 3)

    def _draw_bursts(self, screen: pygame.Surface, cam: tuple[float, float]) -> None:
        now = time.monotonic()
        self.bursts = [b for b in self.bursts if now - b[3] < config.EMP_DRAW_SECONDS]
        for x, y, radius, start in self.bursts:
            grow = (now - start) / config.EMP_DRAW_SECONDS
            pygame.draw.circle(screen, config.COLOR_EMP, (round(x - cam[0]), round(y - cam[1])),
                               max(1, round(radius * (0.4 + 0.6 * grow))), 3)

    def _draw_cores(self, screen: pygame.Surface, cores: list[dict[str, Any]], cam: tuple[float, float]) -> None:
        """Vault cores circle their terminal; dropped cores show a countdown. A carried core is drawn
        by its carrier (ring and icon at the carrier's drawn position), not at its own STATE x/y."""
        vault_index = {team: 0 for team in config.TEAMS}
        for core in cores:
            x, y = core["x"] - cam[0], core["y"] - cam[1]
            if core["state"] == "vault":
                angle = math.tau * vault_index[core["team"]] / config.CORES_PER_VAULT
                vault_index[core["team"]] += 1
                draw_diamond(screen, (x + math.cos(angle) * config.VAULT_CORE_SPACING,
                                       y + math.sin(angle) * config.VAULT_CORE_SPACING), core["team"])
            elif core["state"] == "dropped":
                draw_diamond(screen, (x, y), core["team"])
                timer = self.font.render(f"{core['return_in']:.0f}", True, config.COLOR_CORE)
                screen.blit(timer, timer.get_rect(midtop=(x, y + config.CORE_RADIUS + 2)))

    def _draw_edge_arrow(self, screen: pygame.Surface, player: dict[str, Any], cam: tuple[float, float]) -> None:
        """Carriers are visible to all: if one is off-screen, point at them from the screen edge."""
        sx, sy = player["x"] - cam[0], player["y"] - cam[1]
        if 0 <= sx <= config.SCREEN_WIDTH and 0 <= sy <= config.SCREEN_HEIGHT:
            return
        m = config.EDGE_ARROW_MARGIN
        ax = min(max(sx, m), config.SCREEN_WIDTH - m)
        ay = min(max(sy, m), config.SCREEN_HEIGHT - m)
        angle = math.atan2(sy - ay, sx - ax)
        size = config.EDGE_ARROW_SIZE
        tip = (ax + math.cos(angle) * size, ay + math.sin(angle) * size)
        left = (ax + math.cos(angle + 2.5) * size, ay + math.sin(angle + 2.5) * size)
        right = (ax + math.cos(angle - 2.5) * size, ay + math.sin(angle - 2.5) * size)
        pygame.draw.polygon(screen, team_color(player["team"]), [tip, left, right])
        pygame.draw.polygon(screen, config.COLOR_CORE, [tip, left, right], 2)
