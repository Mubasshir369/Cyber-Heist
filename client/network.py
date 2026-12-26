"""Client networking: talks to the server on background threads (no pygame here).

The game loop (or a bot) only calls connect(), send_input(), send(), poll() and close().
Each TCP connection ("link") has two threads:
* reader thread - blocks on the socket, puts every message in `inbox`, measures RTT from PONG.
* writer thread - drains `outbox`, sends PING every second, and notices a server silent
                  for HEARTBEAT_TIMEOUT seconds.
If a link dies without a BYE, a supervisor thread reconnects with 1 s / 2 s / 4 s backoff and
sends HELLO with the session token, so the server resumes the same player. Each link has a
generation number; threads of an old link see the number change and stop.
"""
from __future__ import annotations

import json
import logging
import queue
import socket
import threading
import time
from pathlib import Path
from typing import Any

from common import config
from common.logger import get_logger
from common.protocol import MessageReader, MessageSender, ProtocolError


class ConnectionFailed(Exception):
    """Could not connect or join; the message is meant to be shown to the player.

    `retryable` is True for network problems (worth another attempt) and False when
    the server refused us (REJECT/ERROR), where retrying would not help.
    """

    def __init__(self, message: str, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


def default_session_path(name: str) -> Path:
    """~/.cyber_heist/session_<name>.json - where the client keeps its reconnect token."""
    return Path.home() / config.SESSION_DIR_NAME / f"session_{name}.json"


class NetworkClient:
    """One player's connection to the game server, with automatic reconnect."""

    def __init__(self, host: str, port: int, name: str, logger: logging.Logger | None = None,
                 session_path: Path | None = None, auto_reconnect: bool = True) -> None:
        self.host = host
        self.port = port
        self.name = name
        self.log = logger or get_logger("CLIENT")
        self.session_path = session_path         # None = keep the token in memory only (bots)
        self.auto_reconnect = auto_reconnect
        self.inbox: queue.Queue[dict[str, Any]] = queue.Queue()   # server -> game thread
        self.outbox: queue.Queue[tuple[str, dict[str, Any]] | None] = queue.Queue(config.CLIENT_SEND_QUEUE_SIZE)
        self.lock = threading.Lock()              # guards generation / link switching
        self.generation = 0
        self.sock: socket.socket | None = None
        self.sender: MessageSender | None = None
        self.reader: MessageReader | None = None
        self.writer_thread: threading.Thread | None = None
        self.welcome: dict[str, Any] = {}
        self.token: str | None = None
        self.status = "disconnected"              # connected / reconnecting / closed
        self.rtt_ms: float | None = None
        self.error: str | None = None             # set once when we give up for good
        self.closed = threading.Event()           # final: no more reconnects
        self.leaving = threading.Event()          # we sent BYE: errors after this are expected
        self.last_recv = time.monotonic()
        self.input_seq = 0
        self.frozen = False                       # test hook used by the bot swarm
        self.reconnects = 0
        self.reconnect_attempt = 0
        self.block_reconnect_until = 0.0          # simulate_drop(): pretend the network is down until then
        self.server_dropped_snapshots = 0         # reported in PONG
        self.server_dropped_inputs = 0            # my INPUTs dropped from the server's full queue (PONG)
        self.done_rx = [0, 0]                     # [messages, bytes] of finished links (F3 HUD)
        self.done_tx = [0, 0]

    # ---- public API ----------------------------------------------------------
    def connect(self) -> dict[str, Any]:
        """First connection. Uses a saved token if there is one. Raises ConnectionFailed."""
        welcome = self._open_session(self._load_session_token())
        self.status = "connected"
        return welcome

    def send_input(self, dx: float, dy: float, aim: float = 0.0, fire: bool = False,
                   interact: bool = False, ability: bool = False,
                   aim_dist: float = config.EMP_RANGE) -> int | None:
        """Queue an INPUT and return its seq_in (for prediction).

        Returns None if it was not sent: while reconnecting, or if the queue is full (a newer one follows).
        """
        if self.status != "connected":
            return None
        self.input_seq += 1
        data = {"seq_in": self.input_seq, "dx": dx, "dy": dy,
                "aim_angle": aim, "fire": fire, "interact": interact, "ability": ability,
                "aim_dist": round(aim_dist, 1)}
        try:
            self.outbox.put_nowait(("INPUT", data))
        except queue.Full:
            return None
        return self.input_seq

    def send(self, msg_type: str, data: dict[str, Any]) -> None:
        """Queue a non-INPUT message (READY, TEAM_SELECT, CHAT). Logged, since these are rare."""
        try:
            self.outbox.put_nowait((msg_type, data))
            self.log.info(f"{msg_type} sent: {data}")
        except queue.Full:
            self.log.warning(f"{msg_type} not sent: send queue full")

    def poll(self) -> list[dict[str, Any]]:
        """Return every message received since the last call (never blocks)."""
        messages = []
        while True:
            try:
                messages.append(self.inbox.get_nowait())
            except queue.Empty:
                return messages

    def traffic(self) -> tuple[int, int, int, int]:
        """(messages in, bytes in, messages out, bytes out) since the first connect."""
        rx_m, rx_b = self.done_rx
        tx_m, tx_b = self.done_tx
        if self.reader is not None and self.sender is not None:
            rx_m, rx_b = rx_m + self.reader.messages, rx_b + self.reader.bytes
            tx_m, tx_b = tx_m + self.sender.messages, tx_b + self.sender.bytes
        return rx_m, rx_b, tx_m, tx_b

    def close(self, reason: str = "quit") -> None:
        """Graceful leave: send BYE, stop the threads, close the socket. No reconnect after this."""
        if self.closed.is_set():
            return
        self.leaving.set()
        if self.status == "connected":
            try:
                self.outbox.put(("BYE", {"reason": reason}), timeout=1.0)
                self.outbox.put(None, timeout=1.0)
            except queue.Full:
                pass
            if self.writer_thread is not None and self.writer_thread.is_alive():
                self.writer_thread.join(config.SHUTDOWN_FLUSH_TIMEOUT)
        self._shutdown()
        self._forget_session()  # after BYE the server removes us, so the token is useless
        self.log.info(f"Disconnected ({reason})")

    def kill(self) -> None:
        """Test hook: close the socket abruptly with no BYE and no reconnect (like a crashed client)."""
        self.auto_reconnect = False
        self._shutdown()

    def freeze(self) -> None:
        """Test hook: stop sending anything (like a frozen laptop) but keep the socket open."""
        self.auto_reconnect = False
        self.frozen = True

    def simulate_drop(self, outage_seconds: float) -> None:
        """Test hook: cut the connection with no BYE and keep 'the network' down for a while.

        The normal reconnect path then runs: backoff, HELLO with token, resume.
        """
        self.log.warning(f"SIMULATED DROP: closing the socket, network 'down' for {outage_seconds:.0f} s")
        self.block_reconnect_until = time.monotonic() + outage_seconds
        sock = self.sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()

    # ---- connecting ------------------------------------------------------------
    def _dial(self) -> tuple[socket.socket, MessageSender, MessageReader]:
        try:
            sock = socket.create_connection((self.host, self.port), timeout=config.CONNECT_TIMEOUT)
        except OSError as exc:
            raise ConnectionFailed(
                f"Cannot reach server at {self.host}:{self.port} ({exc}). "
                "Check the IP, that the server is running, the firewall, and that you are on the same Wi-Fi."
            ) from exc
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.log.info(f"CONNECT to {self.host}:{self.port}")
        return sock, MessageSender(sock), MessageReader(sock)

    def _hello(self, token: str | None,
               reconnect: bool = False) -> tuple[socket.socket, MessageSender, MessageReader, dict[str, Any]]:
        """Dial and send HELLO (with the token if we have one). Returns the link and the reply."""
        sock, sender, reader = self._dial()
        sock.settimeout(config.HANDSHAKE_TIMEOUT)
        hello: dict[str, Any] = {"name": self.name, "version": config.PROTOCOL_VERSION}
        if token:
            hello["token"] = token
        if reconnect:
            hello["reconnect"] = True   # resume me, or say "session_active" - never make a new player
        try:
            sender.send("HELLO", hello)
            self.log.info(f"HELLO sent as {self.name!r}" + (" with reconnect token" if token else ""))
            reply = reader.read()
        except TimeoutError as exc:
            sock.close()
            raise ConnectionFailed(f"Server did not answer within {config.HANDSHAKE_TIMEOUT:.0f} s") from exc
        except (OSError, ProtocolError) as exc:
            sock.close()
            raise ConnectionFailed(f"Handshake failed: {exc}") from exc
        return sock, sender, reader, reply

    def _open_session(self, token: str | None, reconnect: bool = False) -> dict[str, Any]:
        """HELLO -> WELCOME. An expired token falls back to joining as a new player."""
        sock, sender, reader, reply = self._hello(token, reconnect)
        if reply["type"] == "ERROR" and reply["data"].get("code") == "session_active":
            sock.close()  # the server has not noticed our old connection died yet: try again later
            raise ConnectionFailed(f"Server: {reply['data'].get('reason')}", retryable=True)
        if token and reply["type"] == "ERROR" and reply["data"].get("code") == "token_expired":
            sock.close()
            self.log.warning(f"ERROR from server: {reply['data'].get('reason')} - joining as a new player")
            self._forget_session()
            self.token = None
            sock, sender, reader, reply = self._hello(None)
        if reply["type"] != "WELCOME":
            sock.close()
            reason = reply["data"].get("reason", reply["type"])
            self.log.error(f"{reply['type']} from server: code={reply['data'].get('code')} {reason}")
            raise ConnectionFailed(f"Server refused us: {reason}", retryable=False)
        sock.settimeout(None)  # blocking from now on; our own heartbeat check detects silence
        welcome = reply["data"]
        self.welcome, self.token = welcome, welcome["token"]
        if welcome.get("name", self.name) != self.name:  # our name was live elsewhere: we got a new one
            self.log.warning(f"Joined as {welcome['name']!r} ({self.name!r} is already playing)")
            self.session_path = None  # don't overwrite the other window's saved session
        self.log.info(f"WELCOME player_id={welcome['player_id']} team={welcome['team']} "
                      f"resumed={welcome.get('resumed')} phase={welcome.get('phase')}")
        self._save_session()
        self._start_link(sock, sender, reader)
        return welcome

    def _start_link(self, sock: socket.socket, sender: MessageSender, reader: MessageReader) -> None:
        """Make this socket the live link and start its two threads."""
        with self.lock:
            self.generation += 1
            gen = self.generation
            self.sock, self.sender, self.reader = sock, sender, reader
            self.last_recv = time.monotonic()
        threading.Thread(target=self._reader_loop, args=(gen, reader), name=f"net-read-{self.name}",
                         daemon=True).start()
        self.writer_thread = threading.Thread(target=self._writer_loop, args=(gen, sender),
                                              name=f"net-write-{self.name}", daemon=True)
        self.writer_thread.start()

    # ---- link threads ------------------------------------------------------------
    def _reader_loop(self, gen: int, reader: MessageReader) -> None:
        """Receive messages until this link ends."""
        try:
            while gen == self.generation and not self.closed.is_set():
                message = reader.read()
                self.last_recv = time.monotonic()
                msg_type, data = message["type"], message["data"]
                if msg_type == "PONG" and isinstance(data.get("t"), (int, float)):
                    self.rtt_ms = (time.time() - data["t"]) * 1000.0
                    if isinstance(data.get("dropped_snapshots"), int):
                        self.server_dropped_snapshots = data["dropped_snapshots"]
                    if isinstance(data.get("dropped_inputs"), int):
                        self.server_dropped_inputs = data["dropped_inputs"]
                    self.log.debug(f"PONG rtt={self.rtt_ms:.1f} ms")
                elif msg_type == "EVENT":
                    self.log.info(f"EVENT {data}")
                elif msg_type in ("LOBBY", "MATCH_START", "MATCH_END", "CHAT"):
                    self.log.info(f"{msg_type} {data}")
                elif msg_type in ("BYE", "ERROR"):
                    # The server ended the session on purpose (shutdown, kick, protocol error): no reconnect.
                    self.log.warning(f"{msg_type} from server: {data}")
                    self._forget_session()   # e.g. kicked: the server already invalidated the token
                    self._fail(f"Server closed the connection: {data.get('reason', msg_type)}")
                    return
                self.inbox.put(message)
        except ProtocolError as exc:
            self._fail(f"Protocol error from server: {exc}")
        except OSError as exc:
            self._link_lost(gen, f"connection lost: {exc}")

    def _writer_loop(self, gen: int, sender: MessageSender) -> None:
        """Send queued messages and PING every second; detect a silent server."""
        next_ping = time.monotonic()
        try:
            while gen == self.generation and not self.closed.is_set():
                now = time.monotonic()
                if now - self.last_recv > config.HEARTBEAT_TIMEOUT:
                    self._link_lost(gen, f"server silent for {config.HEARTBEAT_TIMEOUT:.0f} s")
                    return
                if now >= next_ping:
                    if not self.frozen:
                        sender.send("PING", {"t": time.time(), "rtt_ms": self.rtt_ms})
                    next_ping = now + config.PING_INTERVAL
                try:
                    item = self.outbox.get(timeout=max(0.0, next_ping - time.monotonic()))
                except queue.Empty:
                    continue
                if item is None:
                    return
                if gen != self.generation:  # this link died while we waited: give the item to the next one
                    self._requeue(item)
                    return
                if not self.frozen:
                    sender.send(*item)
        except (OSError, ProtocolError) as exc:
            self._link_lost(gen, f"send failed: {exc}")

    def _requeue(self, item: tuple[str, dict[str, Any]]) -> None:
        try:
            self.outbox.put_nowait(item)
        except queue.Full:
            pass

    # ---- losing and regaining the link ------------------------------------------
    def _link_lost(self, gen: int, message: str) -> None:
        """The live link died without a BYE: reconnect with the token, or give up."""
        with self.lock:
            if gen != self.generation or self.closed.is_set() or self.leaving.is_set():
                return  # an old link, or we are leaving anyway
            self.generation += 1  # retire the dead link's threads
            self._close_socket()
            if not (self.auto_reconnect and self.token):
                can_retry = False
            else:
                can_retry = True
                self.status = "reconnecting"
                self.reconnect_attempt = 0
        if not can_retry:
            self._fail(f"Connection to server lost: {message}")
            return
        self.log.warning(f"CONNECTION LOST: {message} - reconnecting with token "
                         f"(backoff {'/'.join(f'{d:.0f}' for d in config.RECONNECT_BACKOFF)} s)")
        threading.Thread(target=self._reconnect_loop, name=f"net-reconnect-{self.name}", daemon=True).start()

    def _reconnect_loop(self) -> None:
        """Retry after 1 s, 2 s, 4 s, then every 4 s, until the server's resume window has passed."""
        deadline = time.monotonic() + config.RESUME_WINDOW
        while not self.closed.is_set():
            delays = config.RECONNECT_BACKOFF
            delay = delays[min(self.reconnect_attempt, len(delays) - 1)]
            if self.closed.wait(delay):
                return
            self.reconnect_attempt += 1
            if time.monotonic() > deadline:
                self._fail(f"Could not reconnect within {config.RESUME_WINDOW:.0f} s")
                return
            self.log.info(f"RECONNECT attempt {self.reconnect_attempt} (waited {delay:.0f} s)")
            if time.monotonic() < self.block_reconnect_until:
                self.log.warning("RECONNECT failed: network unreachable (simulated outage)")
                continue
            try:
                welcome = self._open_session(self.token, reconnect=True)
            except ConnectionFailed as exc:
                if not exc.retryable:
                    self._fail(str(exc))
                    return
                self.log.warning(f"RECONNECT failed: {exc}")
                continue
            self.reconnects += 1
            self.status = "connected"
            self.log.info(f"RECONNECTED after {self.reconnect_attempt} attempt(s): "
                          f"resumed={welcome.get('resumed')} player_id={welcome['player_id']}")
            self.inbox.put({"type": "WELCOME", "data": welcome})  # lets the game reset its view
            return

    def _fail(self, message: str) -> None:
        """Give up for good: record the first error, log it and close everything."""
        if self.closed.is_set() or self.leaving.is_set():
            return
        self.error = message
        self.log.error(message)
        self._shutdown()

    def _close_socket(self) -> None:
        if self.reader is not None and self.sender is not None:  # keep traffic totals for F3
            self.done_rx[0] += self.reader.messages
            self.done_rx[1] += self.reader.bytes
            self.done_tx[0] += self.sender.messages
            self.done_tx[1] += self.sender.bytes
            self.reader = self.sender = None
        if self.sock is not None:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.sock.close()

    def _shutdown(self) -> None:
        self.closed.set()
        self.status = "closed"
        with self.lock:
            self.generation += 1
            self._close_socket()

    # ---- session file (token survives a client restart) -------------------------
    def _load_session_token(self) -> str | None:
        if self.session_path is None or not self.session_path.exists():
            return None
        try:
            saved = json.loads(self.session_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if (saved.get("host"), saved.get("port"), saved.get("name")) != (self.host, self.port, self.name):
            return None
        self.log.info(f"Found a saved session token in {self.session_path}, trying to resume")
        return saved.get("token")

    def _save_session(self) -> None:
        if self.session_path is None or not self.token:
            return
        try:
            self.session_path.parent.mkdir(parents=True, exist_ok=True)
            self.session_path.write_text(json.dumps({"host": self.host, "port": self.port, "name": self.name,
                                                     "token": self.token, "saved_at": time.time()}),
                                         encoding="utf-8")
        except OSError as exc:
            self.log.warning(f"Could not save the session file: {exc}")

    def _forget_session(self) -> None:
        if self.session_path is not None:
            try:
                self.session_path.unlink(missing_ok=True)
            except OSError:
                pass
