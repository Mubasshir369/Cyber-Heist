"""Headless bots for load testing: each bot is a real TCP client (via NetworkClient).

Bots press READY in the lobby, and in a match every bot shoots at the nearest enemy
in range (the server decides hits).
Even-numbered bots are raiders: they walk to the enemy terminal, hold E, and carry
the core home. Odd-numbered bots are fighters that chase enemies. All bots return
their own dropped cores and grab dropped enemy cores. Steering is naive
(straight at the goal, random sidestep when stuck on a wall) - good enough for tests.

Run:  python -m tools.bot_swarm --host <SERVER_LAN_IP> --port 5555 --count 5

Test options:
  --duration 20            stop after 20 s (bots send BYE)
  --drop-one-after 10      after 10 s, bot #1 misbehaves, depending on --drop-mode:
     kill   - close the socket with no BYE (crashed client) -> server logs HOLD, LEAVE after 30 s
     freeze - keep the socket open but send nothing (frozen laptop) -> server logs TIMEOUT after 8 s
     reconnect - cut the socket, keep "the network" down for --drop-seconds, then the bot
                 reconnects with its token -> server logs HOLD, then RECONNECT (same player)
"""
from __future__ import annotations

import argparse
import math
import random
import threading
import time
from typing import Any

from client.network import ConnectionFailed, NetworkClient
from common import config
from common.logger import get_logger, setup_logging
from common.map_data import MAPS, GameMap, load_map
from common.signals import install_interrupt_handlers

log = get_logger("SWARM")


class Bot:
    """One fake player: raids or fights, shoots at the nearest enemy, logs its RTT."""

    def __init__(self, index: int, host: str, port: int, prefix: str, role: str = "mixed",
                 player_class: str = "auto", vote: str | None = None) -> None:
        self.name = f"{prefix}{index}"
        self.log = get_logger(f"BOT{index}")
        self.net = NetworkClient(host, port, self.name, self.log)
        self.rng = random.Random()
        self.thread = threading.Thread(target=self.run, name=self.name, daemon=True)
        self.stop = threading.Event()
        self.states_received = 0
        self.state: dict[str, Any] | None = None
        self.ready_sent = False         # one READY per lobby round
        self.class_sent = False         # one class request per lobby round
        self.lobby_players: list[dict[str, Any]] | None = None   # from the last LOBBY
        self.team_asked_at = -config.BOT_TEAM_RETRY   # last TEAM_SELECT with a team (retried if refused)
        self.raider = role in ("raider", "runner") or (role == "mixed" and index % 2 == 0)
        self.shoots = role != "runner"   # runners never fire: handy to test the core loop
        if player_class == "auto":       # raiders hack, fighters tank, runners are ghosts
            player_class = "ghost" if role == "runner" else "hacker" if self.raider else "enforcer"
        self.player_class = player_class
        self.game_map: GameMap | None = None
        self.vote = self.rng.choice(list(MAPS)) if vote == "random" else vote   # lobby MAP_VOTE (None: no vote)
        self.vote_sent = False          # one MAP_VOTE per lobby round
        self.wander = (0.0, 0.0)
        self.next_turn = 0.0
        self.escape = (0.0, 0.0)
        self.escape_until = 0.0
        self.stuck_check_at = 0.0
        self.stuck_check_pos = (0.0, 0.0)

    def _ask_for_team(self, my_id: int, now: float) -> None:
        """Unassigned in the lobby: join the smaller team (a tie: by id, so bots spread out)."""
        if now - self.team_asked_at < config.BOT_TEAM_RETRY or self.lobby_players is None:
            return
        counts = {team: sum(p["team"] == team for p in self.lobby_players) for team in config.TEAMS}
        team = config.TEAMS[my_id % 2] if counts[config.TEAMS[0]] == counts[config.TEAMS[1]] \
            else min(config.TEAMS, key=lambda t: counts[t])
        self.net.send("TEAM_SELECT", {"team": team, "class": self.player_class})
        self.team_asked_at, self.class_sent = now, True

    def run(self) -> None:
        """Connect, then send INPUT at BOT_INPUT_RATE until stopped."""
        stop = self.stop
        try:
            welcome = self.net.connect()
        except ConnectionFailed as exc:
            self.log.error(f"could not join: {exc}")
            return
        my_id = welcome["player_id"]
        self.game_map = load_map(welcome["map"])
        next_report = time.monotonic()
        while not stop.is_set() and not self.net.closed.is_set():
            now = time.monotonic()
            for message in self.net.poll():
                if message["type"] == "WELCOME":  # reconnected (same id if resumed)
                    my_id, self.state, self.ready_sent = message["data"]["player_id"], None, False
                    self.game_map = load_map(message["data"]["map"])
                elif message["type"] == "STATE":
                    self.states_received += 1
                    self.state = message["data"]
                elif message["type"] == "MATCH_START":
                    self.state = None
                    self.vote_sent = False
                    if message["data"]["map"] != self.game_map.name:
                        self.game_map = load_map(message["data"]["map"])   # the map the server picked
                        self.log.info(f"map {self.game_map.name}")
                elif message["type"] == "MATCH_END":
                    self.ready_sent = self.class_sent = False   # the next lobby needs a new READY
                elif message["type"] == "LOBBY":  # bots pick a team, then are always ready to play
                    self.lobby_players = message["data"]["players"]
                    mine = next((p for p in self.lobby_players if p["id"] == my_id), None)
                    if mine is not None and self.vote and not self.vote_sent and mine.get("vote") != self.vote:
                        self.net.send("MAP_VOTE", {"map": self.vote})
                        self.vote_sent = True
                    if mine is not None and mine["team"] is None:
                        self._ask_for_team(my_id, now)
                    elif mine is not None and mine.get("class") != self.player_class and not self.class_sent:
                        self.net.send("TEAM_SELECT", {"team": None, "class": self.player_class})
                        self.class_sent = True
                    elif mine is not None and not mine["ready"] and not self.ready_sent:
                        self.net.send("READY", {"ready": True})
                        self.ready_sent = True
            if self.state is None and self.lobby_players is not None:   # refused (unbalanced)? ask again
                mine = next((p for p in self.lobby_players if p["id"] == my_id), None)
                if mine is not None and mine["team"] is None:
                    self._ask_for_team(my_id, now)
            if now >= next_report:
                rtt = f"{self.net.rtt_ms:.1f} ms" if self.net.rtt_ms is not None else "n/a"
                self.log.info(f"RTT {rtt}, STATE received {self.states_received}")
                next_report = now + config.STATS_INTERVAL
            dx, dy, interact = self._decide_move(my_id, now)
            aim, fire, ability, distance = self._pick_target(my_id)
            self.net.send_input(dx, dy, aim, fire, interact, ability, distance)
            stop.wait(1.0 / config.BOT_INPUT_RATE)
        if self.net.error:
            self.log.warning(f"stopped: {self.net.error}")
        self.net.close("bot finished")

    def _decide_move(self, my_id: int, now: float) -> tuple[float, float, bool]:
        """(dx, dy, interact): walk to the current goal, or wander/chase if there is none."""
        me, _ = self._me_and_nearest_enemy(my_id)
        if me is None or not me["alive"]:
            return 0.0, 0.0, False
        goal = self._goal(me)
        if goal is None:
            if now >= self.next_turn:
                self.wander = self._pick_direction(my_id)
                self.next_turn = now + self.rng.uniform(config.BOT_TURN_MIN, config.BOT_TURN_MAX)
            return self.wander[0], self.wander[1], False
        gx, gy, interact_on_arrival = goal
        if math.hypot(gx - me["x"], gy - me["y"]) <= config.BOT_ARRIVE_RADIUS:
            return 0.0, 0.0, interact_on_arrival
        if self._is_stuck(me, now):
            self.escape = self.rng.choice(((1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0), (1.0, 1.0), (-1.0, -1.0)))
            self.escape_until = now + config.BOT_ESCAPE_SECONDS
        if now < self.escape_until:
            return self.escape[0], self.escape[1], False
        dead = config.BOT_STEER_DEADZONE
        dx = 0.0 if abs(gx - me["x"]) < dead else math.copysign(1.0, gx - me["x"])
        dy = 0.0 if abs(gy - me["y"]) < dead else math.copysign(1.0, gy - me["y"])
        return dx, dy, False

    def _goal(self, me: dict[str, Any]) -> tuple[float, float, bool] | None:
        """Where to walk (x, y, hold E there?), or None to wander/chase."""
        assert self.game_map is not None and self.state is not None
        enemy = next(t for t in config.TEAMS if t != me["team"])
        if me["carrying"] is not None:
            return (*self.game_map.terminal(me["team"]), False)     # bring it home
        dropped = [c for c in self.state["cores"] if c["state"] == "dropped"]
        if dropped:                                                  # return ours / grab theirs
            core = min(dropped, key=lambda c: math.hypot(c["x"] - me["x"], c["y"] - me["y"]))
            return core["x"], core["y"], False
        if self.raider and any(c["team"] == enemy and c["state"] == "vault" for c in self.state["cores"]):
            turret = next((t for t in self.state.get("turrets", []) if t["team"] == enemy), None)
            if turret is not None and not turret["disabled_for"]:
                return turret["x"], turret["y"], True                # hack the turret first (hold E there)
            return (*self.game_map.terminal(enemy), True)           # download
        return None

    def _is_stuck(self, me: dict[str, Any], now: float) -> bool:
        """Every BOT_STUCK_CHECK seconds: did we barely move since the last check?"""
        if now < self.stuck_check_at:
            return False
        moved = math.hypot(me["x"] - self.stuck_check_pos[0], me["y"] - self.stuck_check_pos[1])
        self.stuck_check_at = now + config.BOT_STUCK_CHECK
        self.stuck_check_pos = (me["x"], me["y"])
        return moved < config.BOT_STUCK_DISTANCE and now >= self.escape_until

    def _pick_direction(self, my_id: int) -> tuple[float, float]:
        """Usually head toward the nearest enemy, sometimes wander or stand still."""
        roll = self.rng.random()
        if roll < config.BOT_IDLE_CHANCE:
            return 0.0, 0.0
        me, target = self._me_and_nearest_enemy(my_id)
        if me and target and roll < config.BOT_IDLE_CHANCE + config.BOT_CHASE_CHANCE:
            return float(math.copysign(1, target["x"] - me["x"])), float(math.copysign(1, target["y"] - me["y"]))
        return self.rng.choice((-1.0, 0.0, 1.0)), self.rng.choice((-1.0, 0.0, 1.0))

    def _me_and_nearest_enemy(self, my_id: int) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """My player and the closest living enemy in the latest STATE (either may be None)."""
        if self.state is None:
            return None, None
        players = self.state["players"]
        me = next((p for p in players if p["id"] == my_id), None)
        if me is None or not me["alive"]:
            return me, None
        enemies = [p for p in players if p["team"] != me["team"] and p["alive"]]
        if not enemies:
            return me, None
        return me, min(enemies, key=lambda p: math.hypot(p["x"] - me["x"], p["y"] - me["y"]))

    def _pick_target(self, my_id: int) -> tuple[float, bool, bool, float]:
        """Aim at the nearest living enemy: (aim, fire, use Q, distance).

        Ghosts dash whenever they can, Hackers throw an EMP at enemies in range,
        Enforcers put up a firewall when an enemy comes close.
        """
        me, target = self._me_and_nearest_enemy(my_id)
        ghost = self.player_class == "ghost"
        if me is None or target is None or not self.shoots:
            return 0.0, False, ghost, config.EMP_RANGE
        distance = math.hypot(target["x"] - me["x"], target["y"] - me["y"])
        ability = ghost or (self.player_class == "hacker" and distance <= config.EMP_RANGE) or \
            (self.player_class == "enforcer" and distance <= config.BOT_FIREWALL_RANGE)
        aim = math.atan2(target["y"] - me["y"], target["x"] - me["x"])
        return aim, distance <= config.BOT_SHOOT_RANGE, ability, distance

    def start(self, stop: threading.Event) -> None:
        """Run the bot on its own thread."""
        self.stop = stop
        self.thread.start()


def main() -> None:
    """Parse CLI args and run the swarm."""
    parser = argparse.ArgumentParser(description="Cyber Heist bot swarm")
    parser.add_argument("--host", required=True, help="server LAN IP")
    parser.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    parser.add_argument("--count", type=int, default=5)
    parser.add_argument("--prefix", default="Bot", help="bot name prefix (use different ones per laptop)")
    parser.add_argument("--duration", type=float, default=0.0, help="seconds to run (0 = until Ctrl+C)")
    parser.add_argument("--drop-one-after", type=float, default=0.0, help="seconds before bot 1 misbehaves")
    parser.add_argument("--drop-mode", choices=("kill", "freeze", "reconnect"), default="kill")
    parser.add_argument("--drop-seconds", type=float, default=5.0, help="network outage for --drop-mode reconnect")
    parser.add_argument("--role", choices=("mixed", "raider", "fighter", "runner"), default="mixed",
                        help="mixed = even bots raid, odd bots fight; runner = raider that never shoots")
    parser.add_argument("--class", dest="player_class", choices=("auto", *config.CLASSES), default="auto",
                        help="auto = raiders Hacker, fighters Enforcer, runners Ghost")
    parser.add_argument("--vote", choices=(*MAPS, "random"), help="each bot votes for this map in the lobby")
    parser.add_argument("--log-file")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()
    setup_logging(args.log_file, args.debug)
    install_interrupt_handlers()

    stop = threading.Event()
    bots = [Bot(i, args.host, args.port, args.prefix, args.role, args.player_class, args.vote)
            for i in range(1, args.count + 1)]
    log.info(f"Starting {args.count} bots against {args.host}:{args.port}")
    for bot in bots:
        bot.start(stop)
        time.sleep(config.BOT_START_STAGGER)

    start = time.monotonic()
    dropped = False
    try:
        while any(bot.thread.is_alive() for bot in bots):
            elapsed = time.monotonic() - start
            if args.drop_one_after and not dropped and elapsed >= args.drop_one_after:
                dropped = True
                log.warning(f"Simulating failure of {bots[0].name}: {args.drop_mode}")
                if args.drop_mode == "kill":
                    bots[0].net.kill()
                elif args.drop_mode == "reconnect":
                    bots[0].net.simulate_drop(args.drop_seconds)
                else:
                    bots[0].net.freeze()
            if args.duration and elapsed >= args.duration:
                break
            time.sleep(0.1)
    except KeyboardInterrupt:
        log.info("Ctrl+C received")
    stop.set()
    for bot in bots:
        bot.thread.join(2 * config.SHUTDOWN_FLUSH_TIMEOUT)
    log.info("Swarm finished")


if __name__ == "__main__":
    main()
