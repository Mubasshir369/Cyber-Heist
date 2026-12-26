"""Cyber Heist TCP game server (networking only; the simulation is in game_state.py).

Thread model
------------
* main thread       - accept loop on the listening socket (0.5 s timeout so Ctrl+C works).
* reader thread     - one per client: handshake, then blocking reads of whole frames.
* writer thread     - one per client: drains that client's bounded send queue with sendall().
* game loop thread  - 20 Hz: steps GameState, queues STATE for everyone, checks
                      heartbeats, logs STATS every 5 s.

The game loop never calls a socket function. It only puts messages in queues,
so a slow or frozen client can only ever block its own writer thread.

Reconnect: WELCOME carries a session token. If a connection drops without BYE,
the player's slot is held (see GameState.disconnect_player); a later HELLO with
the token resumes the same player, or gets ERROR token_expired after 30 s.

Run:  python -m server.server --host 0.0.0.0 --port 5555
"""
from __future__ import annotations

import argparse
import os
import queue
import secrets
import socket
import threading
import time
from dataclasses import dataclass
from typing import Any

from common import classes, config
from common.map_data import MAPS
from common.discovery import get_lan_ips
from common.logger import get_logger, setup_logging
from common.ratelimit import LogThrottle, RateLimiter
from common.signals import install_interrupt_handlers
from common.protocol import MessageReader, MessageSender, ProtocolError
from server.admin import AdminConsole
from server.discovery import DiscoveryResponder
from server.entities import Outgoing
from server.game_state import (INPUT_CLAMPED, INPUT_INVALID, INPUT_OK, INPUT_STALE, PHASE_MATCH, GameState,
                               is_number, validate_name)

log = get_logger("SERVER")


@dataclass
class Refusal:
    """Why a HELLO was refused: sent as REJECT (normal refusal) or ERROR (bad/expired token)."""

    msg_type: str
    code: str
    reason: str


class ClientConnection:
    """One connected TCP client: socket, reader thread, writer thread and bounded send queue."""

    def __init__(self, sock: socket.socket, addr: tuple[str, int], server: GameServer) -> None:
        self.sock = sock
        self.addr = f"{addr[0]}:{addr[1]}"
        self.server = server
        self.reader = MessageReader(sock)
        self.sender = MessageSender(sock)
        # Bounded queue: the game loop never blocks on a slow client.
        self.out_queue: queue.Queue[tuple[str, dict[str, Any]] | None] = queue.Queue(config.SEND_QUEUE_SIZE)
        self.closed = threading.Event()
        self.player_id: int | None = None
        self.name = "?"
        self.team = "?"
        self.token = ""
        self.bye_reason: str | None = None   # set when the client said BYE (graceful leave)
        self.no_hold = False                 # kicked/flooding: remove at once, no reconnect slot
        self.kick_reason: str | None = None  # set by the admin `kick` (logged whichever thread closes)
        self.resumed = False                 # joined with a valid token
        self.snapshots_dropped = 0           # STATEs skipped for this client (sent back in PONG)
        self.last_seen = time.monotonic()   # updated on every received message
        self.rtt_ms: float | None = None     # reported by the client in PING
        # Flood guards (sliding windows) and throttled logging of bad input.
        self.msg_limit = RateLimiter(config.MESSAGE_RATE_LIMIT, config.RATE_LIMIT_WINDOW,
                                     config.FLOOD_DISCONNECT_SECONDS, config.RATE_LOG_INTERVAL)
        self.input_limit = RateLimiter(config.INPUT_RATE_LIMIT, config.RATE_LIMIT_WINDOW,
                                       config.FLOOD_DISCONNECT_SECONDS, config.RATE_LOG_INTERVAL)
        self.chat_limit = RateLimiter(config.CHAT_RATE_LIMIT, config.CHAT_RATE_WINDOW,
                                      config.FLOOD_DISCONNECT_SECONDS, config.RATE_LOG_INTERVAL)
        self.bad_input_log = LogThrottle(config.RATE_LOG_INTERVAL)
        self.reader_thread = threading.Thread(target=self.run, name=f"reader-{self.addr}", daemon=True)
        self.writer_thread = threading.Thread(target=self._writer_loop, name=f"writer-{self.addr}", daemon=True)

    def label(self) -> str:
        """Short description for logs."""
        return f"{self.name} (id {self.player_id}, {self.team}, {self.addr})"

    # ---- sending (called from any thread, never blocks) -------------------
    def send(self, msg_type: str, data: dict[str, Any]) -> None:
        """Queue a critical message. If the queue is completely full the client is hopeless: drop it."""
        if self.closed.is_set():
            return
        try:
            self.out_queue.put_nowait((msg_type, data))
        except queue.Full:
            self.server.disconnect(self, "send queue overflow (client too slow)")

    def send_droppable(self, msg_type: str, data: dict[str, Any]) -> bool:
        """Queue a STATE unless the client is lagging. Returns False if it was dropped."""
        if self.closed.is_set():
            return True
        if self.out_queue.qsize() >= config.STATE_QUEUE_LIMIT:
            self.snapshots_dropped += 1
            return False  # a newer snapshot follows in 50 ms, so skipping this one is harmless
        self.send(msg_type, data)
        return True

    def _writer_loop(self) -> None:
        """The only thread that writes to this socket (keeps seq ordered)."""
        try:
            while True:
                item = self.out_queue.get()
                if item is None:  # sentinel: stop
                    return
                self.sender.send(*item)
        except (OSError, ProtocolError) as exc:
            self.server.disconnect(self, f"send failed: {exc}")

    # ---- receiving (reader thread) -----------------------------------------
    def run(self) -> None:
        """Reader thread: handshake, then read messages until the connection ends."""
        reason = "connection closed"
        try:
            if not self._handshake():
                reason = "rejected"
                return
            while not self.closed.is_set():
                message = self.reader.read()
                self.last_seen = time.monotonic()
                self.server.handle_message(self, message)
        except TimeoutError:
            reason = f"handshake timeout (no HELLO within {config.HANDSHAKE_TIMEOUT:.0f} s)"
        except ProtocolError as exc:
            reason = f"protocol error: {exc}"
            self.no_hold = True          # a broken client, not a network drop: no reconnect slot
            self.send_error(exc.code, str(exc))
        except OSError as exc:  # includes ConnectionError("peer closed the connection")
            reason = f"connection lost: {exc}"
        finally:
            self.server.disconnect(self, reason)

    def _handshake(self) -> bool:
        """HELLO -> WELCOME or REJECT. Returns True when the player has joined."""
        self.sock.settimeout(config.HANDSHAKE_TIMEOUT)
        hello = self.reader.read()
        if hello["type"] != "HELLO":
            self._refuse(Refusal("REJECT", "first_message", f"first message must be HELLO, got {hello['type']}"))
            return False
        data = hello["data"]
        log.info(f"HELLO from {self.addr}: name={data.get('name')!r} version={data.get('version')!r} "
                 f"token={'yes' if data.get('token') else 'no'}")
        welcome, refusal = self.server.admit(self, data)
        if welcome is None:
            self._refuse(refusal or Refusal("REJECT", "rejected", "rejected"))
            return False
        self.sender.send("WELCOME", welcome)    # sent before the writer starts, so still one writer
        self.sock.settimeout(None)               # from now on: block; heartbeat detects silence
        self.writer_thread.start()
        self.server.announce_join(self)
        return True

    def _refuse(self, refusal: Refusal) -> None:
        """Send REJECT or ERROR during the handshake (the writer thread is not running yet)."""
        log.warning(f"{refusal.msg_type} -> {self.addr}: code={refusal.code} {refusal.reason}")
        self.server.count("rejections")
        self.sender.send(refusal.msg_type, {"code": refusal.code, "reason": refusal.reason})

    def send_error(self, code: str, reason: str) -> None:
        """Best effort: tell the peer why we are closing, then let the caller close."""
        log.warning(f"ERROR -> {self.addr}: code={code} {reason}")
        self.server.count("errors_sent")
        try:
            if self.writer_thread.is_alive():
                self.send("ERROR", {"code": code, "reason": reason})
                self.flush_and_stop_writer()
            else:
                self.sender.send("ERROR", {"code": code, "reason": reason})
        except OSError:
            pass  # the socket is already broken; nothing more to say

    # ---- closing ---------------------------------------------------------
    def flush_and_stop_writer(self) -> None:
        """Let the writer send what is queued (e.g. BYE), then stop it."""
        try:
            self.out_queue.put(None, timeout=config.SHUTDOWN_FLUSH_TIMEOUT)
        except queue.Full:
            pass
        if self.writer_thread.is_alive():
            self.writer_thread.join(config.SHUTDOWN_FLUSH_TIMEOUT)

    def close_socket(self) -> None:
        """Stop the writer and close the socket (this also wakes a blocked reader)."""
        try:
            self.out_queue.put_nowait(None)
        except queue.Full:
            pass  # writer will fail on the closed socket instead
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


class GameServer:
    """Owns the listening socket, all client connections and the game loop."""

    def __init__(self, host: str, port: int, max_players: int = config.MAX_PLAYERS,
                 match_seconds: float = config.MATCH_SECONDS, min_players: int = config.MIN_PLAYERS_TO_START,
                 name: str | None = None, discovery_port: int | None = config.DISCOVERY_PORT,
                 overtime_seconds: float = config.OVERTIME_SECONDS, admin_console: bool = False,
                 map_name: str = config.MAP_NAME) -> None:
        """admin_console=True reads commands from this terminal's stdin (python -m server.server)."""
        """discovery_port=None turns LAN discovery off; 0 picks any free UDP port (tests)."""
        self.host = host
        self.port = port
        self.name = (name or socket.gethostname())[:config.SERVER_NAME_MAX_LEN]
        self.discovery_port = discovery_port
        self.discovery: DiscoveryResponder | None = None
        self.max_players = max_players
        self.game = GameState(match_seconds=match_seconds, min_players=min_players,
                              overtime_seconds=overtime_seconds, map_name=map_name)
        self.lock = threading.Lock()                       # guards game and clients
        self.clients: dict[int, ClientConnection] = {}     # player_id -> connection
        self.stop_event = threading.Event()
        self.listener: socket.socket | None = None
        self.ready = threading.Event()                     # set once listening (used by tests)
        self.sessions: dict[str, int] = {}                 # reconnect token -> player_id
        self.totals = {"reconnects": 0, "rejections": 0, "errors_sent": 0, "flood_kicks": 0,
                       "admin_kicks": 0}   # since start, under lock
        self.admin = AdminConsole(self)                    # commands run by the game loop between ticks
        self.admin_console = admin_console                 # read them from stdin?
        self.last_stats = {"tick_rate": 0.0, "tick_ms_avg": 0.0, "tick_ms_max": 0.0, "inputs_per_s": 0.0,
                           "snapshots_dropped": 0, "input_drops": 0}   # the last STATS window, under lock
        self.game_thread = threading.Thread(target=self._game_loop, name="game-loop", daemon=True)
        # STATS counters (since the last STATS line); protected by self.lock
        self.inputs_received = 0
        self.inputs_rate_limited = 0
        self.input_problems = {INPUT_CLAMPED: 0, INPUT_STALE: 0, INPUT_INVALID: 0}   # per STATS window
        # touched only by the game loop thread
        self.snapshots_sent = 0
        self.snapshots_dropped = 0
        self.snapshots_dropped_total = 0
        self.input_drops_total = 0              # INPUTs dropped from full per-player queues
        self.ticks_done = 0
        self.tick_work_total = 0.0   # seconds spent doing tick work (not sleeping) since last STATS
        self.tick_work_max = 0.0

    # ---- lifecycle -------------------------------------------------------
    def serve_forever(self) -> None:
        """Bind, start the game loop and accept clients until Ctrl+C."""
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name != "nt":  # on Windows SO_REUSEADDR would let two servers share the port
            self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind((self.host, self.port))
        self.listener.listen(config.LISTEN_BACKLOG)
        self.listener.settimeout(config.ACCEPT_POLL_INTERVAL)
        self.port = self.listener.getsockname()[1]   # the real port, if 0 ("any free port") was asked
        log.info(f"Cyber Heist server v{config.PROTOCOL_VERSION} listening on {self.host}:{self.port} "
                 f"(tick {config.TICK_RATE} Hz, max {self.max_players} players, "
                 f"match {self.game.match_seconds:.0f} s + up to {self.game.overtime_seconds:.0f} s overtime on a tie, "
                 f"min {self.game.min_players} players to start)")
        ips = get_lan_ips()
        log.info("LAN IPs for clients (most likely first): "
                 + (", ".join(ips) if ips else "none found (check your network)"))
        for ip in ips:
            log.info(f"  python -m client.main --host {ip} --port {self.port} --name YourName")
        self._start_discovery()
        self.game_thread.start()
        if self.admin_console:
            self.admin.start()
        self.ready.set()
        try:
            while not self.stop_event.is_set():
                try:
                    sock, addr = self.listener.accept()
                except TimeoutError:
                    continue  # wake up regularly so Ctrl+C is handled
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)  # no Nagle delay
                log.info(f"CONNECT from {addr[0]}:{addr[1]}")
                ClientConnection(sock, addr, self).reader_thread.start()
        except KeyboardInterrupt:
            log.info("Ctrl+C received, shutting down")
        finally:
            self.stop()

    def stop(self) -> None:
        """Send BYE to everyone, close every socket and stop the game loop."""
        if self.stop_event.is_set() and self.listener is None:
            return
        self.stop_event.set()
        with self.lock:
            clients = list(self.clients.values())
        for conn in clients:
            conn.send("BYE", {"reason": "server shutdown"})
        for conn in clients:
            conn.flush_and_stop_writer()
            self.disconnect(conn, "server shutdown")
        if self.listener is not None:
            self.listener.close()
            self.listener = None
        if self.discovery is not None:
            self.discovery.stop()
            self.discovery = None
        if self.game_thread.is_alive():
            self.game_thread.join(config.SHUTDOWN_FLUSH_TIMEOUT)
        log.info("Server stopped")

    def _start_discovery(self) -> None:
        """Answer LAN DISCOVER broadcasts. Optional: if the UDP port is taken, clients type the IP."""
        if self.discovery_port is None:
            log.info("LAN discovery off (--no-discovery)")
            return
        try:
            self.discovery = DiscoveryResponder(self.host, self.discovery_port, self.discovery_info)
        except OSError as exc:
            log.warning(f"LAN discovery off: cannot bind UDP {self.discovery_port} ({exc}). "
                        "Is another server running on this PC? Clients can still type the IP.")
            return
        self.discovery.start()
        log.info(f"Server name for the LAN browser: {self.name!r}")

    def discovery_info(self) -> dict[str, Any]:
        """The numbers an OFFER carries (called on the discovery thread)."""
        with self.lock:
            return {"name": self.name, "tcp_port": self.port, "players": len(self.game.players),
                    "max_players": self.max_players, "phase": self.game.phase, "map_name": self.game.map_name}

    # ---- joining and leaving ---------------------------------------------
    def count(self, total: str) -> None:
        """Increase one of the since-start counters shown in STATS."""
        with self.lock:
            self.totals[total] += 1

    def admit(self, conn: ClientConnection, hello: dict[str, Any]) -> tuple[dict[str, Any] | None, Refusal | None]:
        """Check a HELLO: version first, then either the token (resume) or the name (new player)."""
        version, name, token = hello.get("version"), hello.get("name"), hello.get("token")
        if type(version) is not int or version != config.PROTOCOL_VERSION:
            return None, Refusal("REJECT", "version",
                                 f"version mismatch: server is v{config.PROTOCOL_VERSION}, client sent {version!r}")
        problem = validate_name(name)
        if token is not None:
            welcome, refusal, live = self._admit_with_token(conn, token, hello.get("reconnect") is True)
            if not live:
                return welcome, refusal
            if problem:
                return None, Refusal("REJECT", "bad_name", problem)
            # The token's player is still connected (e.g. a second window with the same --name):
            # never take over a live slot. This connection becomes a new player with a fresh token.
            log.warning(f"HELLO from {conn.addr} carries the token of a live player: joining as a new player")
            return self._admit_new(conn, name, rename_if_taken=True)
        if problem:
            return None, Refusal("REJECT", "bad_name", problem)
        return self._admit_new(conn, name, rename_if_taken=False)

    def _admit_new(self, conn: ClientConnection, name: str,
                   rename_if_taken: bool) -> tuple[dict[str, Any] | None, Refusal | None]:
        """Create a new player with a new token (name already validated)."""
        with self.lock:
            if self.stop_event.is_set():
                return None, Refusal("REJECT", "shutting_down", "server shutting down")
            if len(self.game.players) >= self.max_players:  # held slots count: their owners may come back
                return None, Refusal("REJECT", "full", f"server full ({self.max_players} players)")
            if rename_if_taken:
                name = self.game.unique_name(name)
            elif self.game.name_taken(name):
                return None, Refusal("REJECT", "name_taken", f"name {name!r} already in use")
            player = self.game.add_player(name)
            conn.player_id, conn.name, conn.team = player.player_id, player.name, player.team
            conn.token = secrets.token_hex(config.TOKEN_BYTES)
            self.sessions[conn.token] = player.player_id
            self.clients[player.player_id] = conn
        return self._welcome_data(conn, resumed=False), None

    def _admit_with_token(self, conn: ClientConnection, token: Any,
                          reconnect: bool) -> tuple[dict[str, Any] | None, Refusal | None, bool]:
        """Resume the player that owns this token, but only if their old connection is gone.

        Returns (welcome, refusal, live). live=True means the token's player is still connected
        and this was not a reconnect attempt: the caller makes a new player instead.
        """
        with self.lock:
            player_id = self.sessions.get(token) if isinstance(token, str) else None
            player = self.game.players.get(player_id) if player_id is not None else None
            if player is None:
                return None, Refusal("ERROR", "token_expired",
                                     f"session expired or unknown (slots are held {config.RESUME_WINDOW:.0f} s); "
                                     "join again without a token"), False
            if player_id in self.clients:   # the old connection is still live
                if not reconnect:
                    return None, None, True
                # Our side has not noticed the drop yet (up to the 8 s heartbeat timeout):
                # the client retries with backoff until the slot is held, then resumes.
                return None, Refusal("ERROR", "session_active",
                                     "your old connection is still open on the server; retrying"), False
            conn.player_id, conn.name, conn.team, conn.token = player_id, player.name, player.team, token
            conn.resumed = True
            self.clients[player_id] = conn
            self.game.resume_player(player_id)
            self.totals["reconnects"] += 1
        return self._welcome_data(conn, resumed=True), None, False

    def _welcome_data(self, conn: ClientConnection, resumed: bool) -> dict[str, Any]:
        return {
            "player_id": conn.player_id,
            "name": conn.name,
            "team": conn.team,
            "token": conn.token,
            "resumed": resumed,
            "resume_window": config.RESUME_WINDOW,
            "world": {"width": self.game.map.width, "height": self.game.map.height},
            "map": self.game.map_name,
            "tick_rate": config.TICK_RATE,
            "phase": self.game.phase,
        }

    def announce_join(self, conn: ClientConnection) -> None:
        """Log the join and tell everyone (a resume is announced by the game's EVENT reconnect)."""
        with self.lock:
            count = len(self.clients)
        if conn.resumed:
            log.info(f"RECONNECT {conn.label()}: resumed with token - {count} player(s) online")
            return
        log.info(f"WELCOME/JOIN {conn.label()} - {count} player(s) online")
        self.broadcast("EVENT", {"kind": "join", "player_id": conn.player_id,
                                 "name": conn.name, "team": conn.team})

    def disconnect(self, conn: ClientConnection, reason: str) -> None:
        """Close a connection exactly once, from any thread. Other players are unaffected.

        A graceful end (BYE, kick, server shutdown) removes the player. Anything else
        (error, timeout) holds the slot so the same player can resume with the token.
        """
        with self.lock:
            if conn.closed.is_set():
                return
            conn.closed.set()
            joined = conn.player_id is not None and self.clients.get(conn.player_id) is conn
            held = joined and conn.bye_reason is None and not conn.no_hold and not self.stop_event.is_set()
            if joined:
                del self.clients[conn.player_id]
                if held:
                    self.game.disconnect_player(conn.player_id)
                else:
                    self.game.remove_player(conn.player_id)
                    self.sessions.pop(conn.token, None)
            count = len(self.clients)
        conn.close_socket()
        if held:
            log.warning(f"HOLD {conn.label()}: {reason} - slot kept {config.RESUME_WINDOW:.0f} s "
                        f"for a reconnect - {count} player(s) online")
            return
        if conn.kick_reason is not None:   # the client may close first, as soon as it reads the ERROR
            reason = f"kicked ({conn.kick_reason})"
        elif conn.bye_reason is not None:  # it said BYE: any socket error after that is expected
            reason = f"left ({conn.bye_reason})"
        elif self.stop_event.is_set():
            reason = "server shutdown"
        if not joined:
            log.info(f"CLOSE {conn.addr} before joining: {reason}")
            return
        log.info(f"LEAVE {conn.label()}: {reason} - {count} player(s) online")
        if not self.stop_event.is_set():
            self.broadcast("EVENT", {"kind": "leave", "player_id": conn.player_id,
                                     "name": conn.name, "team": conn.team, "reason": reason})

    # ---- messages ----------------------------------------------------------
    def handle_message(self, conn: ClientConnection, message: dict[str, Any]) -> None:
        """Dispatch one message from a joined client (runs on its reader thread)."""
        msg_type, data = message["type"], message["data"]
        now = time.monotonic()
        if not conn.msg_limit.allow(now):  # flood guard over every message type
            count = conn.msg_limit.log.hit(now)
            if count:
                log.warning(f"RATE LIMIT {conn.label()}: over {config.MESSAGE_RATE_LIMIT} messages/s, "
                            f"discarded {count} since last warning")
            if conn.msg_limit.flooding(now):
                self._kick_for_flood(conn)
            return
        if msg_type == "INPUT":
            self._handle_input(conn, data)
        elif msg_type == "PING":
            self._handle_ping(conn, data)
        elif msg_type == "BYE":
            conn.bye_reason = str(data.get("reason", "bye"))
            log.info(f"BYE from {conn.label()}: {conn.bye_reason}")
            self.disconnect(conn, f"left ({conn.bye_reason})")
        elif msg_type == "READY":
            self._handle_ready(conn, data)
        elif msg_type == "TEAM_SELECT":
            self._handle_team_select(conn, data)
        elif msg_type == "MAP_VOTE":
            self._handle_map_vote(conn, data)
        elif msg_type == "CHAT":
            self._handle_chat(conn, data)
        else:
            log.warning(f"Unexpected {msg_type} from {conn.label()} ignored")

    def _kick_for_flood(self, conn: ClientConnection) -> None:
        """Sustained flood: ERROR flood, then remove the player at once (no reconnect slot)."""
        log.warning(f"FLOOD {conn.label()}: over the limit for {config.FLOOD_DISCONNECT_SECONDS:.0f} s "
                    f"({conn.msg_limit.denied_total} messages discarded) - disconnecting")
        self.count("flood_kicks")
        conn.no_hold = True
        conn.send_error("flood", f"more than {config.MESSAGE_RATE_LIMIT} messages/s for "
                                 f"{config.FLOOD_DISCONNECT_SECONDS:.0f} s")
        self.disconnect(conn, "flood")

    def _handle_input(self, conn: ClientConnection, data: dict[str, Any]) -> None:
        """Rate-limit, validate and apply one INPUT. Bad input is logged and ignored, never fatal."""
        now = time.monotonic()
        allowed = conn.input_limit.allow(now)
        with self.lock:
            self.inputs_received += 1
            if not allowed:
                self.inputs_rate_limited += 1
            else:
                verdict = self.game.apply_input(conn.player_id, data)
                if verdict != INPUT_OK:
                    self.input_problems[verdict] += 1
        if not allowed:
            count = conn.input_limit.log.hit(now)
            if count:
                log.warning(f"RATE LIMIT {conn.label()}: over {config.INPUT_RATE_LIMIT} INPUT/s, "
                            f"discarded {count} since last warning")
        elif verdict != INPUT_OK:
            count = conn.bad_input_log.hit(now)
            if count:
                log.warning(f"BAD INPUT {conn.label()}: {verdict} ({count} since last warning) "
                            f"e.g. {str(data)[:120]}")

    def _handle_ready(self, conn: ClientConnection, data: dict[str, Any]) -> None:
        """READY {ready: bool} - lobby only; the game decides whether the countdown starts."""
        ready = data.get("ready")
        if not isinstance(ready, bool):
            log.warning(f"Bad READY from {conn.label()}: {data}")
            return
        log.info(f"READY {conn.label()}: {ready}")
        with self.lock:
            self.game.set_ready(conn.player_id, ready)
            outgoing = self.game.drain_outbox()
        self.deliver(outgoing)

    def _handle_team_select(self, conn: ClientConnection, data: dict[str, Any]) -> None:
        """TEAM_SELECT {team, class} - lobby only; either may be null (= keep). The game checks balance."""
        team, player_class = data.get("team"), data.get("class")
        team_ok = team is None or team in config.TEAMS
        class_ok = player_class is None or classes.is_class(player_class)
        if not (team_ok and class_ok) or (team is None and player_class is None):
            log.warning(f"Bad TEAM_SELECT from {conn.label()} ignored: {str(data)[:120]}")
            return
        with self.lock:
            if team is not None:
                self.game.select_team(conn.player_id, team)
            if player_class is not None:
                self.game.select_class(conn.player_id, player_class)
            player = self.game.players.get(conn.player_id)  # None if they were just dropped
            if player is not None:
                conn.team = player.team
            outgoing = self.game.drain_outbox()
        log.info(f"TEAM_SELECT {conn.label()}: asked for team={team} class={player_class}")
        self.deliver(outgoing)

    def _handle_map_vote(self, conn: ClientConnection, data: dict[str, Any]) -> None:
        """MAP_VOTE {map} - lobby only; the id must be a known map (or null to withdraw the vote)."""
        map_name = data.get("map")
        if map_name is not None and not isinstance(map_name, str):
            log.warning(f"Bad MAP_VOTE from {conn.label()} ignored: {str(data)[:120]}")
            return
        with self.lock:
            accepted = self.game.vote_map(conn.player_id, map_name)   # unknown id: notice to the player
            pick = self.game.lobby_map()
            outgoing = self.game.drain_outbox()
        if accepted:
            log.info(f"MAP_VOTE {conn.label()}: {map_name} (pick now {pick})")
        else:
            log.warning(f"MAP_VOTE {conn.label()} refused: {str(map_name)[:40]}")
        self.deliver(outgoing)

    def _handle_chat(self, conn: ClientConnection, data: dict[str, Any]) -> None:
        """CHAT {text}: flood guard here (network concern), validation + team routing in the game."""
        now = time.monotonic()
        if not conn.chat_limit.allow(now):
            count = conn.chat_limit.log.hit(now)
            if count:
                log.warning(f"RATE LIMIT {conn.label()}: CHAT over {config.CHAT_RATE_LIMIT} per "
                            f"{config.CHAT_RATE_WINDOW:.0f} s, dropped {count}")
            conn.send("EVENT", {"kind": "notice", "text": "Slow down - too many chat messages"})
            return
        with self.lock:
            accepted = self.game.chat(conn.player_id, data.get("text"))
            outgoing = self.game.drain_outbox()
        if not accepted:
            log.warning(f"Bad CHAT from {conn.label()} dropped: {str(data.get('text'))[:40]!r}")
            conn.send("EVENT", {"kind": "notice", "text": f"Chat must be 1-{config.CHAT_MAX_LEN} characters"})
        self.deliver(outgoing)

    def _handle_ping(self, conn: ClientConnection, data: dict[str, Any]) -> None:
        """Answer the heartbeat and remember the RTT the client reported."""
        rtt = data.get("rtt_ms")
        if is_number(rtt) and 0 <= rtt <= config.MAX_REPORTED_RTT_MS:
            conn.rtt_ms = float(rtt)
        with self.lock:
            player = self.game.players.get(conn.player_id)
            dropped_inputs = player.input_drops if player is not None else 0
        conn.send("PONG", {"t": data.get("t"), "dropped_snapshots": conn.snapshots_dropped,
                           "dropped_inputs": dropped_inputs})
        log.debug(f"PING/PONG {conn.name} rtt={conn.rtt_ms}")

    def deliver(self, outgoing: list[Outgoing]) -> None:
        """Send messages produced by the simulation to everyone, one team, or one player."""
        for out in outgoing:
            self._log_outgoing(out)
            with self.lock:
                targets = [conn for pid, conn in self.clients.items()
                           if (out.to_player is None or pid == out.to_player)
                           and (out.to_team is None or self.game.players[pid].team == out.to_team)]
            for conn in targets:
                conn.send(out.msg_type, out.data)

    @staticmethod
    def _log_outgoing(out: Outgoing) -> None:
        """One readable log line per simulation message (STATE is summarised in STATS instead)."""
        data = out.data
        target = f" -> player {out.to_player}" if out.to_player else f" -> team {out.to_team}" if out.to_team else ""
        if out.msg_type == "EVENT":
            details = " ".join(f"{k}={v}" for k, v in data.items() if k != "kind")
            log.info(f"EVENT {data['kind']} {details}{target}")
        elif out.msg_type == "LOBBY":
            ready = sum(p["ready"] for p in data["players"])
            teams = {t: [p["name"] for p in data["players"] if p["team"] == t] for t in config.TEAMS}
            log.info(f"LOBBY ready {ready}/{len(data['players'])} countdown={data['countdown']} teams={teams}")
        elif out.msg_type == "MATCH_START":
            log.info(f"MATCH_START map {data['map']}, {data['time_left']:.0f} s, {len(data['players'])} players{target}")
        elif out.msg_type == "CHAT":
            log.info(f"CHAT [{data['team']}] {data['sender']}: {data['text']}")
        elif out.msg_type == "MATCH_END":
            mvp = data["mvp"]["name"] if data["mvp"] else None
            log.info(f"MATCH_END winner={data['winner']} reason={data['reason']} score={data['score']} mvp={mvp}")
        else:
            log.info(f"{out.msg_type}{target}")

    # ---- admin console actions (called by server/admin.py on the game-loop thread) --------
    def kick(self, player_id: int, reason: str) -> str:
        """Remove a player at once and invalidate their token. Returns a line for the console.

        Connected: ERROR kicked, then close; the slow part (flushing the ERROR to the socket) runs on
        a short helper thread so the game loop never waits for one client. Held: just remove the slot.
        """
        with self.lock:
            player = self.game.players.get(player_id)
            if player is None:
                return f"No player with id {player_id}"
            name, team = player.name, player.team
            conn = self.clients.get(player_id)
            self.sessions = {t: pid for t, pid in self.sessions.items() if pid != player_id}   # token is dead
            if conn is None:
                self.game.remove_player(player_id)
            else:
                conn.no_hold = True       # a kick never holds a reconnect slot
                conn.kick_reason = reason
            self.totals["admin_kicks"] += 1
        log.warning(f"KICK {name} (id {player_id}) by the admin: {reason}")
        if conn is None:
            self.broadcast("EVENT", {"kind": "leave", "player_id": player_id, "name": name, "team": team,
                                     "reason": f"kicked ({reason})"})
            return f"Kicked held player {name} (id {player_id})"
        threading.Thread(target=self._finish_kick, args=(conn, reason), name=f"kick-{player_id}",
                         daemon=True).start()
        return f"Kicking {name} (id {player_id}): {reason}"

    def _finish_kick(self, conn: ClientConnection, reason: str) -> None:
        conn.send_error("kicked", f"Kicked by the admin: {reason}")
        self.disconnect(conn, f"kicked ({reason})")

    def stats_snapshot(self) -> dict[str, Any]:
        """Numbers for the admin `stats` command: the last STATS window plus live counts and totals."""
        with self.lock:
            clients = len(self.clients)
            return {**self.last_stats, **self.totals, "clients": clients,
                    "held": len(self.game.players) - clients,
                    "snapshots_dropped_total": self.snapshots_dropped_total,
                    "input_drops_total": self.input_drops_total}

    def broadcast(self, msg_type: str, data: dict[str, Any]) -> None:
        """Queue a critical message for every joined client."""
        with self.lock:
            clients = list(self.clients.values())
        for conn in clients:
            conn.send(msg_type, data)

    # ---- game loop thread --------------------------------------------------
    def _game_loop(self) -> None:
        """Fixed 20 Hz loop: simulate, broadcast STATE, check timeouts, log STATS."""
        next_tick = time.monotonic()
        last_stats = next_scoreboard = next_tick
        while not self.stop_event.is_set():
            work_start = time.monotonic()
            self.admin.run_pending()    # typed commands run here, between ticks (never during one)
            with self.lock:
                self.game.step(config.TICK_INTERVAL)
                outgoing = self.game.drain_outbox()
                if len(self.sessions) > len(self.game.players):  # forget tokens of expired slots
                    self.sessions = {t: pid for t, pid in self.sessions.items() if pid in self.game.players}
                in_match = self.game.phase == PHASE_MATCH
                snapshot = self.game.snapshot() if in_match else {}
                # fog of war: one filtered view per team, built here on the server (never trust the client)
                views = {team: self.game.fog_view(snapshot, team) for team in (*config.TEAMS, None)} if in_match else {}
                teams = {pid: self.game.players[pid].team for pid in self.clients}
                targets = [(conn, self.game.players[pid].last_applied_seq) for pid, conn in self.clients.items()]
            self.deliver(outgoing)  # events first, so they arrive before the STATE that shows them
            for conn, ack in (targets if in_match else []):  # STATE only while a match runs
                if conn.send_droppable("STATE", {**views[teams[conn.player_id]], "ack_input": ack}):
                    self.snapshots_sent += 1
                else:
                    self.snapshots_dropped += 1
            self.ticks_done += 1
            if in_match and time.monotonic() >= next_scoreboard:
                self._send_scoreboard([conn for conn, _ in targets])
                next_scoreboard = time.monotonic() + config.SCOREBOARD_INTERVAL
            self._check_timeouts([conn for conn, _ in targets])
            work = time.monotonic() - work_start
            self.tick_work_total += work
            self.tick_work_max = max(self.tick_work_max, work)
            now = time.monotonic()
            if now - last_stats >= config.STATS_INTERVAL:
                self._log_stats(now - last_stats)
                last_stats = now
            next_tick += config.TICK_INTERVAL
            delay = next_tick - time.monotonic()
            if delay > 0:
                self.stop_event.wait(delay)
            else:
                next_tick = time.monotonic()  # we fell behind; don't try to catch up in a burst

    def _send_scoreboard(self, clients: list[ClientConnection]) -> None:
        """SCOREBOARD for the Tab table: game stats plus each client's ping (a network-layer number)."""
        with self.lock:
            rows = self.game.scoreboard()
            pings = {pid: conn.rtt_ms for pid, conn in self.clients.items()}
        for row in rows:
            ping = pings.get(row["id"])
            row["ping"] = round(ping) if ping is not None else None
        for conn in clients:
            conn.send_droppable("SCOREBOARD", {"players": rows})

    def _check_timeouts(self, clients: list[ClientConnection]) -> None:
        """Drop clients that sent nothing (not even PING) for HEARTBEAT_TIMEOUT seconds."""
        now = time.monotonic()
        for conn in clients:
            silent = now - conn.last_seen
            if silent > config.HEARTBEAT_TIMEOUT:
                log.warning(f"TIMEOUT {conn.label()}: silent for {silent:.1f} s")
                self.disconnect(conn, f"timeout (silent {silent:.1f} s)")

    def _log_stats(self, elapsed: float) -> None:
        """Periodic STATS line, then reset the window counters."""
        with self.lock:
            clients = list(self.clients.values())
            held = len(self.game.players) - len(clients)
            totals = dict(self.totals)
            inputs, limited = self.inputs_received, self.inputs_rate_limited
            problems = " ".join(f"{k}={v}" for k, v in self.input_problems.items())
            self.inputs_received = self.inputs_rate_limited = 0
            input_drops, self.game.input_drops = self.game.input_drops, 0
            self.input_drops_total += input_drops
            self.input_problems = dict.fromkeys(self.input_problems, 0)
        rtts = [c.rtt_ms for c in clients if c.rtt_ms is not None]
        avg_rtt = f"{sum(rtts) / len(rtts):.1f} ms" if rtts else "n/a"
        self.snapshots_dropped_total += self.snapshots_dropped
        avg_work_ms = 1000 * self.tick_work_total / max(1, self.ticks_done)
        log.info(f"STATS clients={len(clients)} held={held} inputs/s={inputs / elapsed:.1f} "
                 f"snapshots sent={self.snapshots_sent} dropped={self.snapshots_dropped} "
                 f"(total {self.snapshots_dropped_total}) rate_limited={limited} {problems} "
                 f"input_drops={input_drops} (total {self.input_drops_total}) "
                 f"avg_rtt={avg_rtt} tick_rate={self.ticks_done / elapsed:.1f} Hz "
                 f"tick_ms avg={avg_work_ms:.2f} max={1000 * self.tick_work_max:.2f} "
                 f"reconnects={totals['reconnects']} rejections={totals['rejections']} errors={totals['errors_sent']} "
                 f"flood_kicks={totals['flood_kicks']}")
        for conn in clients:
            rtt = f"{conn.rtt_ms:.1f} ms" if conn.rtt_ms is not None else "n/a"
            log.info(f"  RTT {conn.name}: {rtt}, queued={conn.out_queue.qsize()}")
        with self.lock:   # kept for the admin `stats` command
            self.last_stats = {"tick_rate": self.ticks_done / elapsed, "tick_ms_avg": avg_work_ms,
                               "tick_ms_max": 1000 * self.tick_work_max, "inputs_per_s": inputs / elapsed,
                               "snapshots_dropped": self.snapshots_dropped, "input_drops": input_drops}
        self.snapshots_sent = self.snapshots_dropped = self.ticks_done = 0
        self.tick_work_total = self.tick_work_max = 0.0


def main() -> None:
    """Parse CLI args and run the server."""
    parser = argparse.ArgumentParser(description="Cyber Heist game server")
    parser.add_argument("--host", default=config.DEFAULT_BIND_HOST, help="address to bind (default 0.0.0.0)")
    parser.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    parser.add_argument("--max-players", type=int, default=config.MAX_PLAYERS)
    parser.add_argument("--match-seconds", type=float, default=config.MATCH_SECONDS,
                        help="match length (default 300; use e.g. 60 for quick tests)")
    parser.add_argument("--overtime-seconds", type=float, default=config.OVERTIME_SECONDS,
                        help="overtime cap after a tie at 0:00 (default 120)")
    parser.add_argument("--min-players", type=int, default=config.MIN_PLAYERS_TO_START,
                        help="players needed (all READY, both teams used) to start a match")
    parser.add_argument("--map", default=config.MAP_NAME, choices=list(MAPS),
                        help="map when nobody votes (default heist_v1); the admin command `map` changes it")
    parser.add_argument("--name", help="server name shown in the LAN browser (default: this computer's name)")
    parser.add_argument("--discovery-port", type=int, default=config.DISCOVERY_PORT,
                        help="UDP port for LAN discovery (default 5556)")
    parser.add_argument("--no-discovery", action="store_true", help="don't answer LAN discovery broadcasts")
    parser.add_argument("--no-console", action="store_true",
                        help="don't read admin commands from this terminal (e.g. when run in the background)")
    parser.add_argument("--log-file", help="also write the log to this file")
    parser.add_argument("--debug", action="store_true", help="log every PING/PONG")
    args = parser.parse_args()
    setup_logging(args.log_file, args.debug)
    install_interrupt_handlers()
    discovery_port = None if args.no_discovery else args.discovery_port
    GameServer(args.host, args.port, args.max_players, args.match_seconds, args.min_players,
               args.name, discovery_port, args.overtime_seconds,
               admin_console=not args.no_console, map_name=args.map).serve_forever()


if __name__ == "__main__":
    main()
