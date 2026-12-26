"""Minimap in the top-right corner. Client drawing only.

It draws from the same fog-filtered STATE as the world, so it can never show an enemy the
server didn't send. Walls and bases are pre-rendered once; per frame it only draws a few dots,
the camera box and a small fog layer.
"""
from __future__ import annotations

from typing import Any

import pygame

from client.player_sprite import team_color
from common import config
from common.map_data import GameMap


class Minimap:
    """A scaled-down map with players, cores, turrets, the view box and fog."""

    def __init__(self, game_map: GameMap, scale: float = config.MINIMAP_SCALE) -> None:
        self.scale = scale
        self.size = (round(game_map.width * self.scale), round(game_map.height * self.scale))
        self.rect = pygame.Rect(config.SCREEN_WIDTH - config.MINIMAP_MARGIN - self.size[0], config.MINIMAP_MARGIN,
                                *self.size)
        self.background = self._prerender(game_map)
        self.fog = pygame.Surface(self.size, pygame.SRCALPHA)

    def _prerender(self, game_map: GameMap) -> pygame.Surface:
        surf = pygame.Surface(self.size, pygame.SRCALPHA)
        surf.fill((*config.COLOR_HUD_BG, config.MINIMAP_ALPHA))
        t = game_map.tile * self.scale
        for team in config.TEAMS:
            for c, r in game_map.base_tiles(team):
                pygame.draw.rect(surf, config.BASE_FLOOR_COLORS[team], (c * t, r * t, t + 1, t + 1))
        for c, r in game_map.solid:
            pygame.draw.rect(surf, config.COLOR_WALL_EDGE, (c * t, r * t, t + 1, t + 1))
        return surf

    def _point(self, x: float, y: float) -> tuple[int, int]:
        return round(self.rect.x + x * self.scale), round(self.rect.y + y * self.scale)

    def draw(self, screen: pygame.Surface, state: dict[str, Any], my_id: int, cam: tuple[float, float]) -> None:
        screen.blit(self.background, self.rect)
        players = [p for p in state["players"] if p.get("connected", True)]
        me = next((p for p in players if p["id"] == my_id), None)
        for turret in state.get("turrets", []):
            color = config.COLOR_TURRET_OFF if turret["disabled_for"] else team_color(turret["team"])
            x, y = self._point(turret["x"], turret["y"])
            pygame.draw.rect(screen, color, (x - 3, y - 3, 6, 6), 1)
        for core in state["cores"]:
            if core["state"] in ("vault", "dropped"):
                pygame.draw.circle(screen, config.COLOR_CORE, self._point(core["x"], core["y"]), 2)
        for p in players:
            if not p["alive"]:
                continue
            pos = self._point(p["x"], p["y"])
            if p["carrying"] is not None:
                pygame.draw.circle(screen, config.COLOR_CORE, pos, 5, 1)
            color = config.COLOR_SELF_RING if p["id"] == my_id else team_color(p["team"])
            pygame.draw.circle(screen, color, pos, 3)
        if me is not None:      # shade what my team can't see (the server sent nothing from there anyway)
            self.fog.fill((0, 0, 0, config.FOG_SHADE_ALPHA))
            for p in players:
                if p["team"] == me["team"] and p["alive"]:
                    x, y = p["x"] * self.scale, p["y"] * self.scale
                    pygame.draw.circle(self.fog, (0, 0, 0, 0), (round(x), round(y)), round(config.VISION_RANGE * self.scale))
            screen.blit(self.fog, self.rect)
        view = pygame.Rect(self._point(*cam), (round(config.SCREEN_WIDTH * self.scale),
                                               round(config.SCREEN_HEIGHT * self.scale)))
        pygame.draw.rect(screen, config.COLOR_TEXT, view.clip(self.rect), 1)
        pygame.draw.rect(screen, config.COLOR_WALL_EDGE, self.rect, 1)
