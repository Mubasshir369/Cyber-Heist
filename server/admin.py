"""Server admin console: commands typed in the server terminal.

Threads: a daemon thread blocks on stdin and puts each line in a bounded queue. The game loop
calls run_pending() between ticks, which takes the waiting lines without blocking and runs
them. So a half-typed command never stalls the 20 Hz loop, and commands never run at the
same time as a tick. Every command and its output goes through the logger (timestamped,
also in the log file). A bad command prints its usage and changes nothing.
"""
from __future__ import annotations

import queue
import sys
import threading
from typing import TYPE_CHECKING, Callable, TextIO

from common import config
from common.map_data import MAPS, MAP_TITLES
from common.logger import get_logger
from server.game_state import mvp_points

if TYPE_CHECKING:
    from server.server import GameServer

log = get_logger("ADMIN")

USAGE = {
    "help": "help - this list",
    "list": "list - players: id, name, team, class, ping, score, connected/held (alias: players)",
    "kick": "kick <id|name> [reason] - remove a player; their token stops working",
    "start": "start - start a match now (no READY needed)",
    "end": "end - end the running match now (MATCH_END reason admin)",
    "say": "say <text> - chat message from SERVER to everyone",
    "map": "map [name] - list maps and votes, or set the server map (clears votes; next match)",
    "stats": "stats - tick rate, tick ms, clients, dropped snapshots/inputs",
}
ALIASES = {"players": "list"}


class AdminConsole:
    """Reads commands on its own thread; the game loop runs them between ticks."""

    def __init__(self, server: GameServer, stream: TextIO | None = None) -> None:
        self.server = server
        self.stream = stream if stream is not None else sys.stdin
        self.lines: queue.Queue[str] = queue.Queue(maxsize=config.ADMIN_QUEUE_MAX)
        self.thread = threading.Thread(target=self._read_loop, name="admin-console", daemon=True)
        self.commands: dict[str, Callable[[list[str]], list[str]]] = {
            "help": self._help, "list": self._list, "kick": self._kick, "start": self._start,
            "end": self._end, "say": self._say, "stats": self._stats, "map": self._map,
        }

    def start(self) -> None:
        log.info("Admin console ready: type 'help' in this terminal")
        self.thread.start()

    def _read_loop(self) -> None:
        """Runs on the admin thread: the only place that blocks on stdin."""
        try:
            for line in self.stream:
                self.submit(line)
        except (OSError, ValueError):   # stdin closed or not readable (e.g. started in the background)
            pass
        log.info("Admin console: input closed, no more commands")

    def submit(self, line: str) -> None:
        """Queue one command line (from the reader thread or a test). Never blocks."""
        if not line.strip():
            return
        try:
            self.lines.put_nowait(line.strip())
        except queue.Full:
            log.warning(f"Admin console busy: dropped {line.strip()!r}")

    def run_pending(self) -> None:
        """Called by the game loop between ticks: run every queued command."""
        while True:
            try:
                line = self.lines.get_nowait()
            except queue.Empty:
                return
            for out in self.execute(line):
                log.info(out)

    def execute(self, line: str) -> list[str]:
        """Run one command line and return what to print. Never raises."""
        words = line.strip().lstrip("/").split()
        if not words:
            return []
        name = ALIASES.get(words[0].lower(), words[0].lower())
        log.info(f"ADMIN > {line.strip()}")
        command = self.commands.get(name)
        if command is None:
            return [f"Unknown command {words[0]!r}. Commands:"] + list(USAGE.values())
        try:
            return command(words[1:])
        except Exception as exc:   # a console mistake must never take the server down
            log.error(f"ADMIN command {line.strip()!r} failed: {exc!r}")
            return [f"Command failed: {exc}", "Usage: " + USAGE[name]]

    # ---- commands (run on the game-loop thread, between ticks) ----------------------------------
    def _help(self, args: list[str]) -> list[str]:
        return ["Commands (a leading / is optional):"] + list(USAGE.values())

    def _list(self, args: list[str]) -> list[str]:
        server = self.server
        with server.lock:
            players = list(server.game.players.values())
            pings = {pid: conn.rtt_ms for pid, conn in server.clients.items()}
            phase = server.game.phase
        if not players:
            return [f"No players ({phase})"]
        rows = [f"{len(players)} player(s), phase {phase}:",
                f"{'id':>3}  {'name':<16} {'team':<5} {'class':<9} {'ping':>7}  "
                f"{'K/D/C/R':<9} {'pts':>4}  state"]
        for p in players:
            ping = pings.get(p.player_id)
            ping_text = f"{ping:.0f} ms" if ping is not None else "-"
            score = f"{p.kills}/{p.deaths}/{p.captures}/{p.returns}"
            state = "connected" if p.connected else "held"
            rows.append(f"{p.player_id:>3}  {p.name:<16} {p.team or '-':<5} {p.player_class:<9} {ping_text:>7}  "
                        f"{score:<9} {mvp_points(p):>4}  {state}")
        return rows

    def _kick(self, args: list[str]) -> list[str]:
        if not args:
            return ["Usage: " + USAGE["kick"]]
        player_id = self._find_player(args[0])
        if player_id is None:
            return [f"No player {args[0]!r} (use the id or exact name from 'list')"]
        reason = " ".join(args[1:]) or "kicked by the admin"
        return [self.server.kick(player_id, reason)]

    def _find_player(self, key: str) -> int | None:
        with self.server.lock:
            players = self.server.game.players
            if key.isdigit() and int(key) in players:
                return int(key)
            matches = [p.player_id for p in players.values() if p.name.lower() == key.lower()]
        return matches[0] if len(matches) == 1 else None

    def _start(self, args: list[str]) -> list[str]:
        with self.server.lock:
            problem = self.server.game.force_start()
        return [f"Can't start: {problem}" if problem else "Match started by the admin"]

    def _end(self, args: list[str]) -> list[str]:
        with self.server.lock:
            problem = self.server.game.force_end()
        return [f"Can't end: {problem}" if problem else "Match ended by the admin"]

    def _say(self, args: list[str]) -> list[str]:
        if not args:
            return ["Usage: " + USAGE["say"]]
        with self.server.lock:
            text = self.server.game.server_chat(" ".join(args))
        if text is None:
            return [f"Not sent: chat text must be 1-{config.CHAT_MAX_LEN} characters"]
        return [f"Sent to everyone: {text}"]

    def _map(self, args: list[str]) -> list[str]:
        if len(args) > 1:
            return ["Usage: " + USAGE["map"]]
        with self.server.lock:
            game = self.server.game
            problem = game.set_server_map(args[0].lower()) if args else None
            votes, pick, loaded, server_map = game.map_votes(), game.lobby_map(), game.map_name, game.server_map
        lines = [f"Server map set to {server_map} (votes cleared; used by the next match)"] if args and not problem else []
        if problem:
            lines.append(f"Can't set the map: {problem}")
        lines.append(f"Maps (loaded now: {loaded}, server map: {server_map}, next match: {pick}):")
        lines += [f"  {name:<12} {MAP_TITLES[name]:<12} votes {votes[name]}" for name in MAPS]
        return lines

    def _stats(self, args: list[str]) -> list[str]:
        s = self.server.stats_snapshot()
        return [f"tick {s['tick_rate']:.1f} Hz (target {config.TICK_RATE}), tick work avg {s['tick_ms_avg']:.2f} ms "
                f"max {s['tick_ms_max']:.2f} ms (last {config.STATS_INTERVAL:.0f} s window)",
                f"clients {s['clients']} online, {s['held']} held; inputs/s {s['inputs_per_s']:.1f}",
                f"dropped snapshots {s['snapshots_dropped']} (total {s['snapshots_dropped_total']}), "
                f"dropped inputs {s['input_drops']} (total {s['input_drops_total']})",
                f"since start: reconnects {s['reconnects']}, rejections {s['rejections']}, "
                f"errors {s['errors_sent']}, flood kicks {s['flood_kicks']}, admin kicks {s['admin_kicks']}"]
