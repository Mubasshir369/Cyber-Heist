"""Server browser: pick a LAN server found by discovery, or type an IP (pygame screen, no sockets here).

The search itself (client/discovery.py) runs on a background thread every DISCOVERY_REFRESH
seconds, so the window never freezes while waiting for UDP answers.

Keys: Up/Down select, Enter join, M type an address, F5 search now, Esc quit.
"""
from __future__ import annotations

import threading
import time

import pygame

from client.discovery import ServerOffer, discover_servers, parse_address
from common import config

MAX_ADDRESS_LEN = 64


class ServerBrowser:
    """Returns (host, port) of the chosen server, or None if the player quits."""

    def __init__(self, screen: pygame.Surface, name: str, discovery_port: int = config.DISCOVERY_PORT) -> None:
        self.screen = screen
        self.name = name
        self.discovery_port = discovery_port
        self.font = pygame.font.Font(None, config.FONT_SIZE + 6)
        self.big_font = pygame.font.Font(None, config.HUD_FONT_SIZE + 16)
        self.servers: list[ServerOffer] = []
        self.lock = threading.Lock()          # guards servers / searching (written by the search thread)
        self.searching = False
        self.searches = 0
        self.next_search = 0.0
        self.selected = 0
        self.typing = False                   # manual address entry open
        self.address = ""
        self.message: str | None = None       # e.g. why the last connect failed

    # ---- background search ---------------------------------------------------
    def _search(self) -> None:
        servers = discover_servers(port=self.discovery_port)
        with self.lock:
            self.servers, self.searching = servers, False
            self.searches += 1
            self.selected = min(self.selected, max(0, len(servers) - 1))

    def _maybe_search(self, force: bool = False) -> None:
        with self.lock:
            if self.searching or (not force and time.monotonic() < self.next_search):
                return
            self.searching = True
            self.next_search = time.monotonic() + config.DISCOVERY_REFRESH
        threading.Thread(target=self._search, name="discovery-search", daemon=True).start()

    # ---- main loop -------------------------------------------------------------
    def run(self, message: str | None = None) -> tuple[str, int] | None:
        """Show the browser until a server is chosen (returns (host, port)) or the window closes (None)."""
        self.message = message
        clock = pygame.time.Clock()
        pygame.key.start_text_input()
        while True:
            self._maybe_search()
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    return None
                choice = self._address_event(event) if self.typing else self._list_event(event)
                if choice == "quit":
                    return None
                if isinstance(choice, tuple):
                    return choice
            self._draw()
            pygame.display.flip()
            clock.tick(config.CLIENT_FPS)

    def _list_event(self, event: pygame.event.Event) -> tuple[str, int] | str | None:
        if event.type != pygame.KEYDOWN:
            return None
        with self.lock:
            servers = list(self.servers)
        if event.key == pygame.K_ESCAPE:
            return "quit"
        if event.key == pygame.K_DOWN and servers:
            self.selected = (self.selected + 1) % len(servers)
        elif event.key == pygame.K_UP and servers:
            self.selected = (self.selected - 1) % len(servers)
        elif event.key == pygame.K_F5:
            self._maybe_search(force=True)
        elif event.key == pygame.K_m:
            self.typing, self.address, self.message = True, "", None
        elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER) and servers:
            server = servers[self.selected]
            if not server.compatible:
                self.message = f"{server.name} runs protocol v{server.version}, you have v{config.PROTOCOL_VERSION}"
                return None
            return server.host, server.tcp_port
        return None

    def _address_event(self, event: pygame.event.Event) -> tuple[str, int] | None:
        if event.type == pygame.TEXTINPUT:
            self.address = (self.address + event.text)[:MAX_ADDRESS_LEN]
        elif event.type == pygame.KEYDOWN:
            if event.key == pygame.K_ESCAPE:
                self.typing = False
            elif event.key == pygame.K_BACKSPACE:
                self.address = self.address[:-1]
            elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                parsed = parse_address(self.address)
                if parsed is None:
                    self.message = "Type an address like 192.168.0.105 or 192.168.0.105:5555"
                else:
                    self.typing = False
                    return parsed
        return None

    # ---- drawing -------------------------------------------------------------
    def _text(self, text: str, color: tuple[int, int, int], pos: tuple[float, float], big: bool = False,
              center: bool = False) -> None:
        surf = (self.big_font if big else self.font).render(text, True, color)
        self.screen.blit(surf, surf.get_rect(center=pos) if center else surf.get_rect(topleft=pos))

    def _draw(self) -> None:
        w, h = config.SCREEN_WIDTH, config.SCREEN_HEIGHT
        self.screen.fill(config.COLOR_BACKGROUND)
        self._text("CYBER HEIST - FIND A SERVER", config.COLOR_CORE, (w / 2, 60), big=True, center=True)
        self._text(f"Playing as {self.name}", config.COLOR_TEXT, (w / 2, 100), center=True)
        with self.lock:
            servers, searching, searches = list(self.servers), self.searching, self.searches
        x0, y0 = 140, 160
        for label, dx in (("Server", 0), ("Address", 380), ("Players", 640), ("Phase", 780), ("Reply", 900)):
            self._text(label, config.COLOR_CORE, (x0 + dx, y0))
        for i, s in enumerate(servers):
            y = y0 + 40 + i * 34
            if i == self.selected:
                pygame.draw.rect(self.screen, config.COLOR_CHAT_BOX, (x0 - 14, y - 6, w - 2 * x0 + 28, 32))
            color = config.COLOR_TEXT if s.compatible else config.COLOR_DEAD
            version = "" if s.compatible else f"  (v{s.version})"
            for value, dx in ((s.name + version, 0), (f"{s.host}:{s.tcp_port}", 380),
                              (f"{s.players}/{s.max_players}", 640), (s.phase, 780), (f"{s.reply_ms:.0f} ms", 900)):
                self._text(value, color, (x0 + dx, y))
        if not servers:
            status = "Searching the LAN..." if searches == 0 else \
                "No servers found yet. Check the server runs, the firewall allows UDP 5556, and the Wi-Fi is the same."
            self._text(status, config.COLOR_TEXT, (w / 2, h / 2 - 40), center=True)
        elif searching:
            self._text("refreshing...", config.COLOR_DEAD, (w - x0, y0), center=True)
        if self.typing:
            self._text("Server address (IP or IP:port), Enter to join, Esc to cancel:", config.COLOR_TEXT, (x0, h - 200))
            pygame.draw.rect(self.screen, config.COLOR_CHAT_BOX, (x0 - 10, h - 170, w - 2 * x0 + 20, 40))
            self._text(self.address + "_", config.COLOR_CORE, (x0, h - 160))
        if self.message:
            self._text(self.message, config.COLOR_ERROR, (w / 2, h - 100), center=True)
        self._text("[Up/Down] select   [Enter] join   [M] type an IP   [F5] search again   [Esc] quit",
                   config.COLOR_TEXT, (w / 2, h - 50), center=True)
