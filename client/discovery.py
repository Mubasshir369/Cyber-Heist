"""Client side of LAN discovery: broadcast DISCOVER, collect OFFERs (UDP, standard library only).

Also a small command-line tool to see which servers answer:
    python -m client.discovery
"""
from __future__ import annotations

import argparse
import socket
import time
from dataclasses import dataclass

from common import config
from common.discovery import OFFER, broadcast_addresses, decode, encode, get_lan_ips, make_discover, new_nonce
from common.logger import get_logger, setup_logging

log = get_logger("DISCOVERY")


@dataclass
class ServerOffer:
    """One server that answered."""

    host: str          # the OFFER's source address: where to connect
    tcp_port: int
    name: str
    players: int
    max_players: int
    phase: str
    version: int
    reply_ms: float    # how long the answer took (a rough ping)

    @property
    def compatible(self) -> bool:
        return self.version == config.PROTOCOL_VERSION

    def label(self) -> str:
        return f"{self.name} ({self.host}:{self.tcp_port})"


def discover_servers(timeout: float = config.DISCOVERY_TIMEOUT, port: int = config.DISCOVERY_PORT,
                     targets: list[str] | None = None) -> list[ServerOffer]:
    """Send DISCOVER to every target (default: the LAN broadcast addresses), collect OFFERs.

    Never raises for network trouble: no answer just means an empty list.
    """
    targets = targets if targets is not None else broadcast_addresses(get_lan_ips())
    nonce = new_nonce()
    found: dict[tuple[str, int], ServerOffer] = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)   # allowed to send to x.x.x.255
        sock.bind(("", 0))                                            # any free port, all interfaces
        sent_at = time.monotonic()
        datagram = encode(make_discover(nonce))
        for target in targets:
            try:
                sock.sendto(datagram, (target, port))
            except OSError as exc:  # e.g. an adapter without a route: skip it
                log.debug(f"DISCOVER to {target}:{port} failed: {exc}")
        log.debug(f"DISCOVER sent to {', '.join(targets)} (UDP {port})")
        deadline = sent_at + timeout
        while (left := deadline - time.monotonic()) > 0:
            sock.settimeout(left)
            try:
                data, addr = sock.recvfrom(config.DISCOVERY_MAX_BYTES + 1)
            except TimeoutError:
                break
            except OSError:   # Windows: ICMP "port unreachable" from an earlier send; keep listening
                continue
            offer = decode(data, OFFER)
            if offer is None or offer["nonce"] != nonce:
                continue      # not an answer to this search
            key = (addr[0], offer["tcp_port"])
            if key not in found:  # the same server may answer several broadcasts
                found[key] = ServerOffer(addr[0], offer["tcp_port"], offer["name"], int(offer.get("players", 0)),
                                         int(offer.get("max_players", 0)), str(offer.get("phase", "?")),
                                         offer["version"], (time.monotonic() - sent_at) * 1000.0)
    servers = sorted(found.values(), key=lambda s: (not s.compatible, s.name.lower(), s.host))
    log.info(f"Discovery found {len(servers)} server(s)" +
             (": " + ", ".join(s.label() for s in servers) if servers else ""))
    return servers


def parse_address(text: str, default_port: int = config.DEFAULT_PORT) -> tuple[str, int] | None:
    """'192.168.0.5' or '192.168.0.5:5555' (or a host name) -> (host, port); None if malformed."""
    text = text.strip()
    host, sep, port_text = text.rpartition(":")
    if not sep:
        host, port_text = text, str(default_port)
    if not host or any(c.isspace() for c in host) or not port_text.isdigit():
        return None
    port = int(port_text)
    return (host, port) if 0 < port < 65536 else None


def main() -> None:
    """List the servers that answer on this LAN."""
    parser = argparse.ArgumentParser(description="Find Cyber Heist servers on the LAN")
    parser.add_argument("--discovery-port", type=int, default=config.DISCOVERY_PORT)
    parser.add_argument("--timeout", type=float, default=config.DISCOVERY_TIMEOUT)
    parser.add_argument("--target", action="append", help="send DISCOVER here instead of broadcasting (repeatable)")
    args = parser.parse_args()
    setup_logging(None, False)
    servers = discover_servers(args.timeout, args.discovery_port, args.target)
    if not servers:
        print("No servers answered. Check that a server runs, UDP 5556 is allowed in the firewall, "
              "and you are on the same network; or connect with --host <IP>.")
    for s in servers:
        note = "" if s.compatible else f"  [incompatible: v{s.version}]"
        print(f"{s.name:<24} {s.host}:{s.tcp_port:<6} {s.players}/{s.max_players} {s.phase:<8} "
              f"{s.reply_ms:5.1f} ms{note}")


if __name__ == "__main__":
    main()
