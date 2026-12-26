"""Screen-space overlays for the pygame client: status panel, kill feed, event feed, messages."""
from __future__ import annotations

import time
from typing import Any

import pygame

from client.minimap import Minimap
from common import classes, config
from common.map_data import MAP_TITLES, MAPS, load_map

Color = tuple[int, int, int]


def _class_help() -> str:
    """One line describing the classes, built from the config numbers."""
    parts = []
    for name in config.CLASSES:
        speed = classes.move_speed(name, carrying=False, dashing=False)
        part = f"{classes.label(name)}: {classes.max_hp(name)} HP, {speed:.0f} px/s, " \
               f"download {classes.download_seconds(name):.0f} s"
        if classes.ability(name):
            part += f", Q {classes.ability(name)}"
        parts.append(part)
    return "   |   ".join(parts)


CLASS_HELP = _class_help()


class Feed:
    """A short list of recent text lines that fade out after a few seconds."""

    def __init__(self, max_lines: int, seconds: float) -> None:
        self.max_lines = max_lines
        self.seconds = seconds
        self.lines: list[tuple[float, str, Color]] = []

    def add(self, text: str, color: Color = config.COLOR_TEXT) -> None:
        self.lines.append((time.monotonic(), text, color))
        self.lines = self.lines[-self.max_lines:]

    def recent(self) -> list[tuple[str, Color]]:
        now = time.monotonic()
        return [(text, color) for added, text, color in self.lines if now - added < self.seconds]


def team_color(team: str | None) -> Color:
    return config.TEAM_COLORS.get(team or "", config.COLOR_TEXT)


class Hud:
    """Draws everything that does not move with the camera."""

    def __init__(self) -> None:
        self.font = pygame.font.Font(None, config.FONT_SIZE + 6)
        self.big_font = pygame.font.Font(None, config.HUD_FONT_SIZE + 8)
        self.kill_feed = Feed(config.KILL_FEED_MAX, config.KILL_FEED_SECONDS)
        self.event_feed = Feed(config.EVENT_FEED_MAX, config.EVENT_FEED_SECONDS)
        self.kill_feed_top = config.KILL_FEED_TOP   # set below the minimap when a map loads
        self.previews: dict[str, pygame.Surface] = {}   # lobby map previews, built once per map
        self.overtime_banner_until = 0.0   # time.monotonic() until which "OVERTIME" is shown big

    def on_event(self, data: dict[str, Any]) -> None:
        """Turn an EVENT into a feed line."""
        kind = data.get("kind")
        if kind == "join":
            self.event_feed.add(f"{data.get('name')} joined {data.get('team')}", team_color(data.get("team")))
        elif kind == "leave":
            self.event_feed.add(f"{data.get('name')} left", team_color(data.get("team")))
        elif kind == "kill":
            killer = f"{data['turret']} turret" if data.get("turret") else data.get("killer") or "?"
            self.kill_feed.add(f"{killer}  >>  {data.get('victim')}", team_color(data.get("team") or data.get("turret")))
        elif kind == "pickup":
            self.event_feed.add(f"{data.get('name')} has the {data.get('core_team')} core!", config.COLOR_CORE)
        elif kind == "drop":
            self.event_feed.add(f"{data.get('name')} dropped a core", config.COLOR_CORE)
        elif kind == "return":
            by = f" by {data['by']}" if data.get("by") else ""
            self.event_feed.add(f"{data.get('core_team')} core returned{by}", team_color(data.get("core_team")))
        elif kind == "capture":
            self.event_feed.add(f"{data.get('name')} captured a core for {data.get('team')}!", team_color(data.get("team")))
        elif kind == "notice":
            self.event_feed.add(str(data.get("text")), config.COLOR_ERROR)
        elif kind == "disconnect":
            self.event_feed.add(f"{data.get('name')} lost connection (slot kept {data.get('hold_seconds', 0):.0f} s)",
                                team_color(data.get("team")))
        elif kind == "reconnect":
            self.event_feed.add(f"{data.get('name')} reconnected", team_color(data.get("team")))
        elif kind == "emp" and data.get("stunned"):
            self.event_feed.add(f"{data.get('by')}'s EMP stunned {', '.join(data['stunned'])}", config.COLOR_EMP)
        elif kind == "overtime":
            minutes, seconds = divmod(int(data.get("seconds", 0)), 60)
            self.event_feed.add(f"Tie at 0:00 - OVERTIME: next capture wins ({minutes}:{seconds:02d} max)",
                                config.COLOR_OVERTIME)
            self.overtime_banner_until = time.monotonic() + config.OVERTIME_BANNER_SECONDS
        elif kind == "turret_hacked":
            self.event_feed.add(f"{data.get('by')} hacked the {data.get('team')} turret "
                                f"({data.get('seconds', 0):.0f} s offline)", config.COLOR_HACK)
        elif kind == "turret_online":
            self.event_feed.add(f"The {data.get('team')} turret is back online", team_color(data.get("team")))
        elif kind == "core_respawn":
            self.event_feed.add(f"A {data.get('core_team')} core is back in its vault", team_color(data.get("core_team")))

    def draw(self, screen: pygame.Surface, me: dict[str, Any] | None, name: str, team: str,
             ping_ms: float | None, state: dict[str, Any] | None, hint: str | None,
             player_count: int | None = None) -> None:
        """Status (top-left), score (top-centre), kill feed (top-right), events (bottom-left), hints.

        player_count: everyone in the match (from SCOREBOARD); STATE only lists who we can see (fog)."""
        if player_count is None:
            player_count = len(state["players"]) if state else 0
        self._draw_status(screen, me, name, team, ping_ms, player_count)
        if state is not None:
            self._draw_score(screen, state)
        if hint:
            self.center_text(screen, hint, config.COLOR_CORE, 7)
        for i, (text, color) in enumerate(self.kill_feed.recent()):
            surf = self.font.render(text, True, color)
            screen.blit(surf, surf.get_rect(topright=(config.SCREEN_WIDTH - 16, self.kill_feed_top + i * 24)))
        self._draw_feeds(screen)
        if me is not None and not me["alive"]:
            self.center_text(screen, f"Eliminated - respawning in {me['respawn_in']:.1f} s", config.COLOR_ERROR, 0)
        elif me is not None and me.get("stun"):
            self.center_text(screen, "STUNNED", config.COLOR_STUN, -2)
        if time.monotonic() < self.overtime_banner_until:
            self.center_text(screen, "OVERTIME - next capture wins!", config.COLOR_OVERTIME, -4)

    def _draw_score(self, screen: pygame.Surface, state: dict[str, Any]) -> None:
        """RED score : BLUE score, and the match clock once matches have one."""
        red, blue = (self.big_font.render(str(state["score"][t]), True, team_color(t)) for t in config.TEAMS)
        mid = config.SCREEN_WIDTH // 2
        screen.blit(red, red.get_rect(topright=(mid - 16, 14)))
        screen.blit(blue, blue.get_rect(topleft=(mid + 16, 14)))
        colon = self.big_font.render(":", True, config.COLOR_TEXT)
        screen.blit(colon, colon.get_rect(midtop=(mid, 14)))
        overtime = state.get("overtime", False)
        if state.get("time_left") or overtime:
            minutes, seconds = divmod(int(state["time_left"]), 60)
            text, color = (f"OVERTIME {minutes}:{seconds:02d}  -  next capture wins", config.COLOR_OVERTIME) \
                if overtime else (f"{minutes}:{seconds:02d}", config.COLOR_TEXT)
            clock = self.font.render(text, True, color)
            screen.blit(clock, clock.get_rect(midtop=(mid, 44)))

    def _draw_status(self, screen: pygame.Surface, me: dict[str, Any] | None, name: str, team: str,
                     ping_ms: float | None, player_count: int) -> None:
        panel = pygame.Surface((420, 92), pygame.SRCALPHA)
        panel.fill((*config.COLOR_HUD_BG, 160))
        screen.blit(panel, (10, 10))
        ping = f"{ping_ms:.0f} ms" if ping_ms is not None else "--"
        screen.blit(self.big_font.render(f"{name}  |  Team {team or 'none'}  |  Ping {ping}", True, team_color(team)), (20, 18))
        screen.blit(self.big_font.render(f"Players {player_count}", True, config.COLOR_TEXT), (20, 44))
        hp, max_hp = (me["hp"], me["max_hp"]) if me else (0, config.PLAYER_MAX_HP)
        bar = pygame.Rect(20, 74, 200, 16)
        pygame.draw.rect(screen, config.COLOR_HP_BACK, bar)
        pygame.draw.rect(screen, config.COLOR_HP, (bar.x, bar.y, bar.w * hp / max_hp, bar.h))
        screen.blit(self.font.render(f"HP {hp}", True, config.COLOR_TEXT), (bar.right + 10, bar.y - 1))
        if me is not None:
            screen.blit(self.font.render(self._class_status(me), True, config.COLOR_CORE), (bar.right + 80, bar.y - 1))

    @staticmethod
    def _class_status(me: dict[str, Any]) -> str:
        """e.g. 'Ghost  Q dash ready', 'Hacker  Q 2.4 s' or 'Ghost  Q blocked: carrying'."""
        text = classes.label(me["class"])
        ability, ticks = classes.ability(me["class"]), me["ability_cd"]
        if ability == classes.DASH and not classes.can_dash(me["class"], me["carrying"] is not None):
            text += "  Q blocked: carrying"
        elif ability:
            text += f"  Q {ability} ready" if ticks == 0 else f"  Q {ticks * config.TICK_INTERVAL:.1f} s"
        return text

    def center_text(self, screen: pygame.Surface, text: str, color: Color, line: int) -> None:
        """Draw a line of big text centred on the screen (line 0 = middle, +1 = below)."""
        surf = self.big_font.render(text, True, color)
        screen.blit(surf, surf.get_rect(center=(config.SCREEN_WIDTH / 2, config.SCREEN_HEIGHT / 2 + line * 40)))

    def _text(self, screen: pygame.Surface, text: str, color: Color, center: tuple[float, float],
              big: bool = False) -> None:
        font = self.big_font if big else self.font
        surf = font.render(text, True, color)
        screen.blit(surf, surf.get_rect(center=center))

    def draw_lobby(self, screen: pygame.Surface, lobby: dict[str, Any] | None, my_id: int) -> None:
        """Team columns with READY flags, the countdown, and the keys to press."""
        screen.fill(config.COLOR_BACKGROUND)
        w, h = config.SCREEN_WIDTH, config.SCREEN_HEIGHT
        self._text(screen, "CYBER HEIST - LOBBY", config.COLOR_CORE, (w / 2, 60), big=True)
        if lobby is None:
            self._text(screen, "Waiting for the lobby...", config.COLOR_TEXT, (w / 2, h / 2))
            return
        columns = ((config.TEAMS[0], w / 5), (None, w / 2), (config.TEAMS[1], w * 4 / 5))   # RED | unassigned | BLUE
        for team, x in columns:
            members = [p for p in lobby["players"] if p["team"] == team]
            if team is None and not members:
                continue
            title = team or "UNASSIGNED"
            self._text(screen, f"{title}  ({len(members)})", team_color(team), (x, 140), big=True)
            for row, p in enumerate(members):
                mark = classes.label(p.get("class", config.DEFAULT_CLASS)) + ("  READY" if p["ready"] else "  not ready")
                if not p.get("connected", True):
                    mark += "  (reconnecting...)"
                you = "  (you)" if p["id"] == my_id else ""
                color = config.COLOR_TEXT if p["ready"] else config.COLOR_DEAD
                self._text(screen, f"{p['name']}{you}  -  {mark}", color, (x, 190 + row * 32))
        mine = next((p for p in lobby["players"] if p["id"] == my_id), None)
        if mine is not None and mine["team"] is None:
            self._text(screen, "Pick a team: press 1 for RED or 2 for BLUE", config.COLOR_PROGRESS, (w / 2, h - 210),
                       big=True)
        if lobby["countdown"] is not None:
            self._text(screen, f"Match starts in {lobby['countdown']:.0f}", config.COLOR_CORE, (w / 2, h - 170), big=True)
        else:
            self._text(screen, f"Waiting: at least {lobby['min_players']} players, both teams, everyone READY",
                       config.COLOR_TEXT, (w / 2, h - 170))
        self._draw_map_vote(screen, lobby, mine, (w / 2, h - 330))
        self._text(screen, "[1] join RED   [2] join BLUE   [3] Hacker   [4] Enforcer   [5] Ghost   "
                           "[V] vote map   [R] ready   [Enter] team chat", config.COLOR_TEXT, (w / 2, h - 110))
        self._text(screen, CLASS_HELP, config.COLOR_DEAD, (w / 2, h - 80))
        self._draw_feeds(screen)

    def _preview(self, name: str) -> pygame.Surface:
        if name not in self.previews:
            self.previews[name] = Minimap(load_map(name), scale=config.LOBBY_PREVIEW_SCALE).background
        return self.previews[name]

    def _draw_map_vote(self, screen: pygame.Surface, lobby: dict[str, Any], mine: dict[str, Any] | None,
                       top: tuple[float, float]) -> None:
        """The map the match will use (preview + name) and the votes per map; my vote is marked."""
        pick = lobby.get("map")
        if pick not in MAPS:
            return
        x, y = top
        preview = self._preview(pick)
        screen.blit(preview, preview.get_rect(midtop=(round(x), round(y))))
        self._text(screen, f"Map: {MAP_TITLES[pick]}", config.COLOR_CORE, (x, y + preview.get_height() + 16))
        votes, my_vote = lobby.get("votes", {}), mine.get("vote") if mine else None
        parts = [f"{'> ' if name == my_vote else ''}{MAP_TITLES[name]} {votes.get(name, 0)}" for name in lobby.get("maps", MAPS)]
        self._text(screen, "votes:  " + "   |   ".join(parts), config.COLOR_TEXT, (x, y + preview.get_height() + 42))

    def draw_scoreboard(self, screen: pygame.Surface, rows: list[dict[str, Any]], my_id: int) -> None:
        """Tab: name, team, class, kills, deaths, captures and ping of everyone, best first per team."""
        w = config.SCREEN_WIDTH
        height = 110 + 28 * max(1, len(rows))
        panel = pygame.Surface((config.SCOREBOARD_WIDTH, height), pygame.SRCALPHA)
        panel.fill((*config.COLOR_HUD_BG, 200))
        top = 80
        screen.blit(panel, ((w - config.SCOREBOARD_WIDTH) // 2, top))
        self._text(screen, "SCOREBOARD", config.COLOR_CORE, (w / 2, top + 24), big=True)
        columns = (("Player", -260), ("Team", -110), ("Class", -10), ("K", 90), ("D", 140), ("C", 190), ("Ping", 260))
        for label, dx in columns:
            self._text(screen, label, config.COLOR_CORE, (w / 2 + dx, top + 62))
        if not rows:
            self._text(screen, "waiting for the first update...", config.COLOR_DEAD, (w / 2, top + 96))
            return
        order = {team: i for i, team in enumerate(config.TEAMS)}       # RED first, as in the score
        rows = sorted(rows, key=lambda p: (order.get(p["team"], len(order)), -p["captures"], -p["kills"], p["deaths"]))
        for i, p in enumerate(rows):
            ping = "-" if p.get("ping") is None else f"{p['ping']} ms"
            name = p["name"] + ("  (you)" if p["id"] == my_id else "") + ("" if p.get("connected", True) else "  (away)")
            values = (name, p["team"] or "-", classes.label(p["class"]), p["kills"], p["deaths"], p["captures"], ping)
            color = config.COLOR_SELF_RING if p["id"] == my_id else team_color(p["team"])
            if not p.get("connected", True):
                color = config.COLOR_DEAD
            for (label, dx), value in zip(columns, values):
                self._text(screen, str(value), color, (w / 2 + dx, top + 96 + i * 28))

    def draw_results(self, screen: pygame.Surface, results: dict[str, Any] | None, seconds_left: float) -> None:
        """Winner, score, MVP and a per-player table, over a dark panel."""
        w, h = config.SCREEN_WIDTH, config.SCREEN_HEIGHT
        panel = pygame.Surface((w, h), pygame.SRCALPHA)
        panel.fill((*config.COLOR_HUD_BG, 210))
        screen.blit(panel, (0, 0))
        if results is None:
            self._text(screen, "Match over - waiting for the next lobby...", config.COLOR_TEXT, (w / 2, h / 2), big=True)
            return
        winner = results["winner"]
        title = "DRAW" if winner == "DRAW" else f"{winner} WINS"
        self._text(screen, title, team_color(winner), (w / 2, 70), big=True)
        score = results["score"]
        self._text(screen, f"{score['RED']}  :  {score['BLUE']}", config.COLOR_TEXT, (w / 2, 110), big=True)
        reason = {"overtime_capture": "decided by the first capture in overtime",
                  "overtime_draw": "no capture in overtime",
                  "admin": "match ended by the server admin"}.get(results.get("reason", ""))
        if reason:
            self._text(screen, reason, config.COLOR_OVERTIME, (w / 2, 34))
        mvp = results["mvp"]
        mvp_text = f"MVP: {mvp['name']} ({mvp['team']})" if mvp else "MVP: nobody scored"
        self._text(screen, mvp_text, config.COLOR_PROGRESS, (w / 2, 150), big=True)
        columns = (("Player", -330), ("Team", -150), ("Kills", -40), ("Deaths", 60), ("Captures", 170), ("Returns", 290))
        for label, dx in columns:
            self._text(screen, label, config.COLOR_CORE, (w / 2 + dx, 210))
        rows = sorted(results["players"], key=lambda p: (p["team"] != winner, p["team"], -p["captures"], -p["kills"]))
        for i, p in enumerate(rows):
            y = 245 + i * 28
            values = (p["name"], p["team"], p["kills"], p["deaths"], p["captures"], p["returns"])
            for (label, dx), value in zip(columns, values):
                self._text(screen, str(value), team_color(p["team"]), (w / 2 + dx, y))
        self._text(screen, f"Back to the lobby in {max(0.0, seconds_left):.0f} s", config.COLOR_TEXT, (w / 2, h - 60))

    def _draw_feeds(self, screen: pygame.Surface) -> None:
        for i, (text, color) in enumerate(reversed(self.event_feed.recent())):
            screen.blit(self.font.render(text, True, color), (20, config.SCREEN_HEIGHT - 30 - i * 24))

    def draw_net_panel(self, screen: pygame.Surface, lines: list[str]) -> None:
        """F3 network panel (bottom-right)."""
        line_h = 22
        width = config.NET_PANEL_WIDTH
        rect = pygame.Rect(config.SCREEN_WIDTH - width - 10, config.SCREEN_HEIGHT - 20 - line_h * len(lines),
                           width, line_h * len(lines) + 10)
        panel = pygame.Surface(rect.size, pygame.SRCALPHA)
        panel.fill((*config.COLOR_HUD_BG, 190))
        screen.blit(panel, rect)
        for i, text in enumerate(lines):
            screen.blit(self.font.render(text, True, config.COLOR_TEXT), (rect.x + 10, rect.y + 6 + i * line_h))

    def draw_banner(self, screen: pygame.Surface, text: str) -> None:
        """A strip across the top-middle of the screen (used while reconnecting)."""
        surf = self.big_font.render(text, True, config.COLOR_ERROR)
        rect = surf.get_rect(midtop=(config.SCREEN_WIDTH / 2, 80)).inflate(24, 12)
        panel = pygame.Surface(rect.size, pygame.SRCALPHA)
        panel.fill((*config.COLOR_HUD_BG, 200))
        screen.blit(panel, rect)
        screen.blit(surf, surf.get_rect(center=rect.center))

    def draw_error(self, screen: pygame.Surface, message: str) -> None:
        """Full-screen connection error."""
        screen.fill(config.COLOR_BACKGROUND)
        self.center_text(screen, "Connection lost", config.COLOR_ERROR, -1)
        self.center_text(screen, message, config.COLOR_ERROR, 0)
        self.center_text(screen, "Press any key to exit", config.COLOR_TEXT, 1)
