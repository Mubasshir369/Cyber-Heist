"""Rate limiting for the server's per-client message handling (pure logic, no sockets).

RateLimiter is a sliding window: at most `limit` events in any `window` seconds. It also
notices a *sustained* flood (denials keep happening for `sustain` seconds with no quiet
window in between), which the server answers with ERROR flood + disconnect.

LogThrottle keeps the log readable under attack: the first problem is logged at once,
later ones are summed up at most once per interval.

Both take `now` as an argument, so tests can drive them with a fake clock.
"""
from __future__ import annotations

from collections import deque


class LogThrottle:
    """Decides when to log a repeating problem: the first time, then at most once per interval."""

    def __init__(self, interval: float) -> None:
        self.interval = interval
        self.last_log: float | None = None
        self.pending = 0                 # problems since the last log line

    def hit(self, now: float) -> int:
        """Record one problem. Returns how many to report now (0 = stay quiet for now)."""
        self.pending += 1
        if self.last_log is None or now - self.last_log >= self.interval:
            count, self.pending, self.last_log = self.pending, 0, now
            return count
        return 0


class RateLimiter:
    """At most `limit` events per sliding `window` seconds, with sustained-flood detection."""

    def __init__(self, limit: int, window: float, sustain: float, log_interval: float) -> None:
        self.limit = limit
        self.window = window
        self.sustain = sustain
        self.events: deque[float] = deque()   # times of the allowed events inside the window
        self.denied_total = 0
        self.flood_start: float | None = None  # first denial of the current flood
        self.last_denied: float | None = None
        self.log = LogThrottle(log_interval)

    def allow(self, now: float) -> bool:
        """True if one more event fits in the window (and records it); False if over the limit."""
        while self.events and now - self.events[0] >= self.window:
            self.events.popleft()
        if len(self.events) < self.limit:
            self.events.append(now)
            if self.last_denied is not None and now - self.last_denied >= self.window:
                self.flood_start = None        # a full window without a denial: the flood is over
            return True
        self.denied_total += 1
        if self.flood_start is None:
            self.flood_start = now
        self.last_denied = now
        return False

    def flooding(self, now: float) -> bool:
        """True once denials have continued for `sustain` seconds."""
        return (self.flood_start is not None and self.last_denied is not None
                and now - self.last_denied < self.window and now - self.flood_start >= self.sustain)
