"""Server side of LAN discovery: answer DISCOVER broadcasts with an OFFER (UDP, own thread).

It runs beside the TCP server and never touches the game loop: the OFFER's numbers come
from a small callback that reads them under the server lock.
"""
from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable
from typing import Any

from common import config
from common.discovery import DISCOVER, decode, encode, make_offer
from common.logger import get_logger
from common.ratelimit import LogThrottle, RateLimiter

log = get_logger("DISCOVERY")


class DiscoveryResponder:
    """UDP socket on DISCOVERY_PORT; replies to valid DISCOVERs from any LAN host."""

    def __init__(self, bind_host: str, port: int, info: Callable[[], dict[str, Any]]) -> None:
        """info() returns {name, tcp_port, players, max_players, phase} for the OFFER."""
        self.info = info
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((bind_host, port))          # raises OSError if the port is taken
        self.sock.settimeout(config.ACCEPT_POLL_INTERVAL)   # so stop() is noticed
        self.port = self.sock.getsockname()[1]
        self.stop_event = threading.Event()
        self.limits: dict[str, RateLimiter] = {}    # per source IP
        self.request_log = LogThrottle(config.RATE_LOG_INTERVAL)
        self.ignored_log = LogThrottle(config.RATE_LOG_INTERVAL)
        self.offers_sent = 0
        self.thread = threading.Thread(target=self._run, name="discovery", daemon=True)

    def start(self) -> None:
        self.thread.start()
        log.info(f"LAN discovery listening on UDP {self.port}")

    def stop(self) -> None:
        self.stop_event.set()
        self.sock.close()   # wakes the thread's recvfrom at once
        self.thread.join(2 * config.ACCEPT_POLL_INTERVAL)

    def _run(self) -> None:
        while not self.stop_event.is_set():
            try:
                data, addr = self.sock.recvfrom(config.DISCOVERY_MAX_BYTES + 1)  # +1: notice oversize
            except TimeoutError:
                continue
            except OSError as exc:  # stop() closed the socket, or Windows reports an earlier ICMP "port unreachable"
                if self.stop_event.is_set():
                    return
                log.debug(f"recvfrom error ignored: {exc}")
                continue
            self.handle(data, addr)

    def handle(self, data: bytes, addr: tuple[str, int]) -> bool:
        """Answer one datagram. Returns True if an OFFER was sent."""
        now = time.monotonic()
        message = decode(data, DISCOVER)
        if message is None:
            count = self.ignored_log.hit(now)
            if count:
                log.warning(f"Ignored {count} bad discovery datagram(s), last from {addr[0]}:{addr[1]} "
                            f"({len(data)} bytes)")
            return False
        if not self._allow(addr[0], now):
            return False
        offer = make_offer(message["nonce"], **self.info())
        try:
            self.sock.sendto(encode(offer), addr)
        except OSError as exc:
            log.warning(f"OFFER to {addr[0]}:{addr[1]} failed: {exc}")
            return False
        self.offers_sent += 1
        count = self.request_log.hit(now)
        if count:
            log.info(f"DISCOVER from {addr[0]}:{addr[1]} (v{message['version']}) -> OFFER "
                     f"{offer['name']!r} tcp {offer['tcp_port']}, {offer['players']} players "
                     f"({count} request(s) since last log)")
        return True

    def _allow(self, ip: str, now: float) -> bool:
        """At most DISCOVERY_RATE_LIMIT answers per second per source IP."""
        if ip not in self.limits and len(self.limits) >= config.DISCOVERY_MAX_SOURCES:
            self.limits.clear()  # bounded memory even if someone spoofs many addresses
        limiter = self.limits.setdefault(ip, RateLimiter(config.DISCOVERY_RATE_LIMIT, config.RATE_LIMIT_WINDOW,
                                                         config.FLOOD_DISCONNECT_SECONDS, config.RATE_LOG_INTERVAL))
        if limiter.allow(now):
            return True
        count = limiter.log.hit(now)
        if count:
            log.warning(f"RATE LIMIT discovery from {ip}: over {config.DISCOVERY_RATE_LIMIT}/s, ignored {count}")
        return False
