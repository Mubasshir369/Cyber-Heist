"""Sound effects. Client only; never required: no audio device or a missing file means silence.

The WAV files are made by `python -m tools.make_sounds` (assets/sounds/). M toggles mute.
"""
from __future__ import annotations

from pathlib import Path

import pygame

from common import config
from common.logger import get_logger

log = get_logger("SOUND")
ROOT = Path(__file__).resolve().parents[1]   # project root (sound files are found from any cwd)
NAMES = ("shoot", "hit", "hurt", "death", "pickup", "capture", "emp", "wall", "hack", "turret")
EVENT_SOUNDS = {"pickup": "pickup", "capture": "capture", "emp": "emp", "firewall": "wall",
                "turret_hacked": "hack"}   # EVENT kind -> sound (kills are handled in main.py)


class SoundBank:
    """Loads what it can at start; play() is a no-op for anything missing."""

    def __init__(self, folder: str | Path | None = None) -> None:
        folder = Path(folder) if folder is not None else ROOT / config.SOUND_DIR
        self.sounds: dict[str, pygame.mixer.Sound] = {}
        self.muted = False
        try:
            if not pygame.mixer.get_init():
                pygame.mixer.init()
        except pygame.error as exc:
            log.warning(f"No audio device ({exc}): sound effects are off")
            return
        missing = []
        for name in NAMES:
            path = Path(folder) / f"{name}.wav"
            try:
                sound = pygame.mixer.Sound(str(path))
            except (pygame.error, FileNotFoundError, OSError):
                missing.append(name)
                continue
            sound.set_volume(config.SOUND_VOLUME)
            self.sounds[name] = sound
        if missing:
            log.warning(f"Sound files missing in {folder}: {', '.join(missing)} (run python -m tools.make_sounds)")

    def play(self, name: str) -> None:
        """Play one effect (overlapping is fine); nothing happens if muted or the file is missing."""
        sound = self.sounds.get(name)
        if sound is not None and not self.muted:
            sound.play()

    def toggle_mute(self) -> bool:
        """Returns True if sound is now muted."""
        self.muted = not self.muted
        return self.muted
