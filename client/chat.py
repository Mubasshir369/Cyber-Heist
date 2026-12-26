"""Team chat box: Enter opens it, Enter sends, Esc cancels. No networking here.

main.py routes keyboard events here while the box is open (so typing "w" does
not move the player) and sends whatever handle_event() returns as a CHAT message.
"""
from __future__ import annotations

import time
from typing import Any

import pygame

from common import config


class ChatBox:
    """Typing state plus a short log of received team messages."""

    def __init__(self) -> None:
        self.font = pygame.font.Font(None, config.FONT_SIZE + 6)
        self.typing = False
        self.buffer = ""
        self.lines: list[tuple[float, str, tuple[int, int, int]]] = []

    def open(self) -> None:
        self.typing, self.buffer = True, ""
        pygame.key.start_text_input()

    def close(self) -> None:
        self.typing, self.buffer = False, ""
        pygame.key.stop_text_input()

    def handle_event(self, event: pygame.event.Event) -> str | None:
        """Use one event while typing. Returns the text to send when Enter is pressed."""
        if event.type == pygame.TEXTINPUT:
            self.buffer = (self.buffer + event.text)[:config.CHAT_MAX_LEN]
        elif event.type == pygame.KEYDOWN:
            if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                text = self.buffer.strip()
                self.close()
                return text or None
            if event.key == pygame.K_ESCAPE:
                self.close()
            elif event.key == pygame.K_BACKSPACE:
                self.buffer = self.buffer[:-1]
        return None

    def on_chat(self, data: dict[str, Any]) -> None:
        """Add a received CHAT: our own team's, or a SERVER broadcast from the admin console."""
        if data.get("team") is None:   # admin broadcast from the server console
            self.lines.append((time.monotonic(), f"[SERVER] {data.get('text')}", config.COLOR_PROGRESS))
        else:
            color = config.TEAM_COLORS.get(data.get("team", ""), config.COLOR_TEXT)
            self.lines.append((time.monotonic(), f"[TEAM] {data.get('sender')}: {data.get('text')}", color))
        self.lines = self.lines[-config.CHAT_LOG_MAX:]

    def draw(self, screen: pygame.Surface) -> None:
        """Recent messages above the event feed, and the input line while typing."""
        now = time.monotonic()
        visible = [(text, color) for added, text, color in self.lines
                   if self.typing or now - added < config.CHAT_LOG_SECONDS]
        base_y = config.SCREEN_HEIGHT - 190
        for i, (text, color) in enumerate(reversed(visible)):
            screen.blit(self.font.render(text, True, color), (20, base_y - i * 24))
        if self.typing:
            box = pygame.Rect(16, base_y + 28, config.SCREEN_WIDTH // 2, 28)
            pygame.draw.rect(screen, config.COLOR_CHAT_BOX, box)
            pygame.draw.rect(screen, config.COLOR_CORE, box, 1)
            cursor = "_" if int(now * 2) % 2 == 0 else " "
            prompt = self.font.render(f"Team: {self.buffer}{cursor}", True, config.COLOR_TEXT)
            screen.blit(prompt, (box.x + 6, box.y + 5))
