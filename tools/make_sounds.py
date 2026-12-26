"""Generate the game's small sound effects as WAV files (standard library only: wave, math, random).

    python -m tools.make_sounds            # writes assets/sounds/*.wav

The sounds are synthesized (tones, sweeps and noise with a short fade), so the repository needs no
downloaded audio. The client plays whichever files exist; a missing file is simply silent.
"""
from __future__ import annotations

import argparse
import math
import random
import struct
import wave
from pathlib import Path

from common import config

RATE = 22050


def envelope(i: int, n: int, attack: float = 0.01) -> float:
    """Fast fade-in, linear fade-out: no clicks."""
    a = max(1, int(attack * RATE))
    return min(1.0, i / a) * (1.0 - i / n)


def tone(start_hz: float, end_hz: float, seconds: float, square: bool = False, volume: float = 0.5) -> list[float]:
    """A pitch sweep from start_hz to end_hz."""
    n = int(seconds * RATE)
    out, phase = [], 0.0
    for i in range(n):
        hz = start_hz + (end_hz - start_hz) * i / n
        phase += math.tau * hz / RATE
        s = math.sin(phase)
        if square:
            s = 1.0 if s >= 0 else -1.0
        out.append(s * volume * envelope(i, n))
    return out


def noise(seconds: float, volume: float = 0.4, seed: int = 1) -> list[float]:
    rng = random.Random(seed)
    n = int(seconds * RATE)
    return [rng.uniform(-1, 1) * volume * envelope(i, n) for i in range(n)]


def mix(*parts: list[float]) -> list[float]:
    n = max(len(p) for p in parts)
    return [sum(p[i] for p in parts if i < len(p)) for i in range(n)]


def seq(*parts: list[float]) -> list[float]:
    return [s for p in parts for s in p]


SOUNDS = {
    "shoot": lambda: tone(1200, 500, 0.07, square=True, volume=0.18),
    "hit": lambda: noise(0.05, 0.25, seed=2),
    "hurt": lambda: mix(tone(180, 90, 0.16, volume=0.5), noise(0.08, 0.2, seed=3)),
    "death": lambda: tone(500, 70, 0.45, square=True, volume=0.22),
    "pickup": lambda: seq(tone(660, 660, 0.06), tone(880, 880, 0.06), tone(1320, 1320, 0.09)),
    "capture": lambda: seq(tone(523, 523, 0.1), tone(659, 659, 0.1), tone(784, 784, 0.1), tone(1047, 1047, 0.25)),
    "emp": lambda: mix(tone(900, 120, 0.35, volume=0.3), noise(0.35, 0.25, seed=4)),
    "wall": lambda: tone(110, 110, 0.25, square=True, volume=0.18),
    "hack": lambda: seq(tone(1500, 1500, 0.05, square=True, volume=0.15), tone(1000, 1000, 0.05, square=True,
                                                                               volume=0.15),
                        tone(1500, 1500, 0.08, square=True, volume=0.15)),
    "turret": lambda: tone(420, 260, 0.12, square=True, volume=0.16),
}


def write_wav(path: Path, samples: list[float]) -> None:
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes(b"".join(struct.pack("<h", int(max(-1.0, min(1.0, s)) * 32767)) for s in samples))


def main() -> None:
    parser = argparse.ArgumentParser(description="Write the sound effects to a folder")
    parser.add_argument("--out", default=config.SOUND_DIR, help=f"folder (default {config.SOUND_DIR})")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, make in SOUNDS.items():
        write_wav(out / f"{name}.wav", make())
        print(f"wrote {out / name}.wav")


if __name__ == "__main__":
    main()
