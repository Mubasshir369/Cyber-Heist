"""Cyber Heist pygame client: lobby (1/2 team, 3/4/5 class, R ready), then WASD, mouse aim, click to fire,
hold E, Q ability.
Enter opens team chat in any scene. F3 shows the network panel. F9 simulates a network drop (reconnect test).

Scenes follow the server: LOBBY message -> lobby screen, MATCH_START -> the match,
MATCH_END -> results screen (then the server sends LOBBY again).

pygame is used only for the window, input and drawing. All networking is in
client/network.py, which runs on its own threads. The client never decides
anything: it sends INPUT and draws what the server's STATE says. Other players are drawn
100 ms in the past, blended between snapshots (client/interpolation.py); my own player is
predicted from my inputs and corrected by every STATE (client/prediction.py).
If the connection drops, network.py reconnects with the session token; meanwhile
a "Reconnecting..." banner is shown and the next WELCOME resets the view.

Run:  python -m client.main --name Alice                      (server browser: LAN discovery)
      python -m client.main --host <SERVER_LAN_IP> --port 5555 --name Alice   (direct)
"""
from __future__ import annotations

import argparse
import math
import sys
import time
from pathlib import Path
from typing import Any

import pygame

from client.browser import ServerBrowser
from client.chat import ChatBox
from client.hud import Hud
from client.interpolation import SnapshotBuffer
from client.network import ConnectionFailed, NetworkClient, default_session_path
from client.prediction import Predictor
from common.physics import Motion
from client.renderer import WorldRenderer
from client.sound import EVENT_SOUNDS, SoundBank
from common import config
from common.logger import get_logger, setup_logging
from common.map_data import MAPS, load_map
from common.signals import install_interrupt_handlers

log = get_logger("CLIENT")


class NetMeter:
    """Numbers for the F3 network panel: rates measured once per NET_METER_INTERVAL."""

    def __init__(self) -> None:
        self.last_time = time.monotonic()
        self.last_traffic = (0, 0, 0, 0)
        self.rates = (0.0, 0.0, 0.0, 0.0)   # packets in/s, KB in/s, packets out/s, KB out/s

    def lines(self, net: NetworkClient, snapshots: SnapshotBuffer, predictor: Predictor, fps: float) -> list[str]:
        now = time.monotonic()
        traffic = net.traffic()
        if now - self.last_time >= config.NET_METER_INTERVAL:
            elapsed = now - self.last_time
            deltas = [new - old for new, old in zip(traffic, self.last_traffic)]
            self.rates = (deltas[0] / elapsed, deltas[1] / elapsed / 1024, deltas[2] / elapsed, deltas[3] / elapsed / 1024)
            self.last_time, self.last_traffic = now, traffic
        ping = f"{net.rtt_ms:.0f} ms" if net.rtt_ms is not None else "--"
        rx_p, rx_kb, tx_p, tx_kb = self.rates
        return [
            f"NETWORK (F3)   {net.status}",
            f"server {net.host}:{net.port}",
            f"ping {ping}    fps {fps:.0f}",
            f"in  {rx_p:5.1f} pkt/s  {rx_kb:6.1f} KB/s",
            f"out {tx_p:5.1f} pkt/s  {tx_kb:6.1f} KB/s",
            f"dropped by server: {net.server_dropped_snapshots} snapshots, {net.server_dropped_inputs} inputs",
            f"missing ticks {snapshots.missing_ticks}   late {snapshots.late}",
            f"interp buffer {snapshots.buffered_ms(now):4.0f} ms  starved {snapshots.starved}",
            f"prediction: {len(predictor.pending)} pending  fixes {predictor.corrections}",
            f"last fix {predictor.last_error:.1f} px   reconnects {net.reconnects}",
        ]


class GameView:
    """Holds the latest server data and draws it; turns keyboard/mouse into INPUT."""

    def __init__(self, screen: pygame.Surface, welcome: dict[str, Any], name: str) -> None:
        """Build the view; welcome["map"] names a map in common/map_data.py."""
        self.screen = screen
        self.my_id: int = welcome["player_id"]
        self.my_team: str = welcome["team"]
        self.my_name = name
        self.renderer = WorldRenderer(load_map(welcome["map"]))
        self.hud = Hud()
        self.chat = ChatBox()
        self.state: dict[str, Any] | None = None          # newest STATE (HUD numbers)
        self.snapshots = SnapshotBuffer()                  # for drawing 100 ms behind, blended
        self.view_state: dict[str, Any] | None = None      # what was drawn this frame
        self.predictor = Predictor(self.renderer.map)      # my own player, ahead of the server
        self.camera = (0.0, 0.0)
        self.phase: str = welcome.get("phase", "LOBBY")
        self.lobby: dict[str, Any] | None = None
        self.results: dict[str, Any] | None = None
        self.results_until = 0.0
        self.show_net = False                              # F3 toggles the network panel
        self.scoreboard: list[dict[str, Any]] = []         # last SCOREBOARD (shown while Tab is held)
        self.net_meter = NetMeter()
        self._place_kill_feed()
        self.sound = SoundBank()                           # silent if the mixer or the files are missing
        self.next_shot_sound = 0.0
        self.seen_turret_shots: set[int] = set()

    def handle(self, message: dict[str, Any]) -> None:
        """Use one server message."""
        msg_type, data = message["type"], message["data"]
        if msg_type == "WELCOME":  # after a reconnect: maybe a new id (if the token had expired)
            self.my_id, self.my_team = data["player_id"], data["team"]
            self.load_map(data["map"])
            self.phase, self.state = data.get("phase", "LOBBY"), None
            self.snapshots.clear()
            self.predictor.reset()
            self.hud.event_feed.add("Reconnected" + (" - same player" if data.get("resumed") else " as a new player"),
                                    config.COLOR_CORE)
        elif msg_type == "STATE":
            self.state = data
            self._turret_sounds(data)
            self.snapshots.push(data, time.monotonic())
            me = self.me()
            if me is not None and me["alive"] and me.get("connected", True):
                walls = [(frozenset(tuple(t) for t in w["tiles"]), w["until_tick"]) for w in data["walls"]]
                self.predictor.reconcile(Motion(me["x"], me["y"], me["dash"], me["ability_cd"], me["stun"]),
                                         data["ack_input"], me["class"], me["carrying"] is not None,
                                         data["tick"], walls)
            else:
                self.predictor.reset()  # dead: the server moves me (respawn); follow it
        elif msg_type == "EVENT":
            self.hud.on_event(data)
            self._event_sound(data)
            if data.get("kind") == "emp":   # the renderer draws a fading ring
                self.renderer.add_burst(data["x"], data["y"], data["radius"], time.monotonic())
        elif msg_type == "CHAT":
            self.chat.on_chat(data)
        elif msg_type == "LOBBY":
            self.phase, self.lobby = "LOBBY", data
            mine = next((p for p in data["players"] if p["id"] == self.my_id), None)
            if mine is not None:
                self.my_team = mine["team"]
        elif msg_type == "MATCH_START":
            self.load_map(data["map"])        # every client loads the map the server picked
            self.phase, self.state = "MATCH", None
            self.snapshots.clear()
            self.predictor.reset()
            mine = next((p for p in data["players"] if p["id"] == self.my_id), None)
            if mine is not None:
                self.my_team = mine["team"]
        elif msg_type == "SCOREBOARD":
            self.scoreboard = data["players"]
        elif msg_type == "MATCH_END":
            self.phase, self.results = "RESULTS", data
            self.results_until = time.monotonic() + data["results_seconds"]

    def load_map(self, name: str) -> None:
        """Switch to another map (MATCH_START or WELCOME name it). Same map: nothing to do."""
        if name == self.renderer.map.name:
            return
        if name not in MAPS:   # can't happen with the same protocol version (the HELLO version check)
            log.error(f"Server picked map {name!r}, which this client does not have; keeping {self.renderer.map.name}")
            return
        log.info(f"Loading map {name}")
        self.renderer = WorldRenderer(load_map(name))
        self.predictor.map = self.renderer.map      # same Predictor (keeps its counters), new walls
        self.predictor.reset()
        self._place_kill_feed()

    def _place_kill_feed(self) -> None:
        self.hud.kill_feed_top = self.renderer.minimap.rect.bottom + config.KILL_FEED_GAP

    def _event_sound(self, data: dict[str, Any]) -> None:
        """Play the sound for an EVENT (kills only when I'm the killer or the victim)."""
        kind = data.get("kind")
        if kind == "kill":
            if self.my_id in (data.get("killer_id"), data.get("victim_id")):
                self.sound.play("death")
        elif kind in EVENT_SOUNDS:
            self.sound.play(EVENT_SOUNDS[kind])

    def _turret_sounds(self, state: dict[str, Any]) -> None:
        """A sound for each turret shot that appears in this STATE."""
        shots = {b["id"] for b in state["bullets"] if b.get("kind") == "turret"}
        if shots - self.seen_turret_shots:
            self.sound.play("turret")
        self.seen_turret_shots = shots

    def on_local_fire(self, fire: bool) -> None:
        """Shot sound right away when I fire (at most once per FIRE_COOLDOWN); the server decides the hit."""
        me, now = self.me(), time.monotonic()
        if fire and me is not None and me["alive"] and now >= self.next_shot_sound:
            self.sound.play("shoot")
            self.next_shot_sound = now + config.FIRE_COOLDOWN

    def toggle_mute(self) -> None:
        """M: sound on/off."""
        muted = self.sound.toggle_mute()
        self.hud.event_feed.add("Sound off (M)" if muted else "Sound on (M)", config.COLOR_TEXT)

    def lobby_key(self, key: int) -> tuple[str, dict[str, Any]] | None:
        """In the lobby: 1/2 pick a team, 3/4/5 a class, R toggles READY. Returns a message to send, if any."""
        if self.phase != "LOBBY":
            return None
        if key == pygame.K_1:
            return "TEAM_SELECT", {"team": config.TEAMS[0], "class": None}
        if key == pygame.K_2:
            return "TEAM_SELECT", {"team": config.TEAMS[1], "class": None}
        class_keys = dict(zip((pygame.K_3, pygame.K_4, pygame.K_5), config.CLASSES))
        if key in class_keys:
            return "TEAM_SELECT", {"team": None, "class": class_keys[key]}
        if key == pygame.K_v and self.lobby is not None:   # vote for the next map in the list
            maps = self.lobby.get("maps") or list(MAPS)
            mine = next((p for p in self.lobby["players"] if p["id"] == self.my_id), None)
            current = (mine or {}).get("vote") or self.lobby.get("map")
            following = maps[(maps.index(current) + 1) % len(maps)] if current in maps else maps[0]
            return "MAP_VOTE", {"map": following}
        if key == pygame.K_r and self.lobby is not None:
            mine = next((p for p in self.lobby["players"] if p["id"] == self.my_id), None)
            return "READY", {"ready": not (mine and mine["ready"])}
        return None

    def me(self, state: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """My player in `state` (default: the newest STATE). None before the first one."""
        state = state or self.state
        if state is None:
            return None
        return next((p for p in state["players"] if p["id"] == self.my_id), None)

    def read_input(self) -> tuple[float, float, float, bool, bool, bool, float]:
        """WASD + mouse + E + Q -> (dx, dy, aim_angle, fire, interact, ability, aim_dist). The server validates it."""
        keys = pygame.key.get_pressed()
        dx = float(int(keys[pygame.K_d]) - int(keys[pygame.K_a]))
        dy = float(int(keys[pygame.K_s]) - int(keys[pygame.K_w]))
        if self.chat.typing:  # keys are text while chatting: stand still, don't shoot
            dx = dy = 0.0
        me = self.me(self.view_state)  # aim from where my player is drawn
        aim, aim_dist = 0.0, config.EMP_RANGE
        if me is not None:
            mouse_x, mouse_y = pygame.mouse.get_pos()
            ax, ay = mouse_x - (me["x"] - self.camera[0]), mouse_y - (me["y"] - self.camera[1])
            aim, aim_dist = math.atan2(ay, ax), math.hypot(ax, ay)   # an EMP lands at the mouse
        fire = pygame.mouse.get_pressed()[0] and not self.chat.typing
        interact = bool(keys[pygame.K_e]) and not self.chat.typing
        ability = bool(keys[pygame.K_q]) and not self.chat.typing
        return dx, dy, aim, fire, interact, ability, aim_dist

    def draw(self, ping_ms: float | None, banner: str | None = None, alpha: float = 1.0,
             frame_dt: float = 0.0) -> None:
        """Draw one frame of the current scene (plus a banner while reconnecting).

        alpha: how far we are through the current input tick (0..1), for smooth predicted movement.
        """
        if self.phase == "LOBBY":
            self.hud.draw_lobby(self.screen, self.lobby, self.my_id)
        else:
            self._draw_match(ping_ms, alpha, frame_dt)
            if self.phase == "RESULTS":
                self.hud.draw_results(self.screen, self.results, self.results_until - time.monotonic())
        self.chat.draw(self.screen)
        if banner:
            self.hud.draw_banner(self.screen, banner)

    def _draw_match(self, ping_ms: float | None, alpha: float, frame_dt: float) -> None:
        """World 100 ms in the past, blended, with my player predicted; camera on me; HUD from the newest STATE."""
        self.view_state = self.snapshots.sample(time.monotonic()) or self.state
        predicted = self.predictor.drawn_position(alpha, frame_dt)
        newest_me = self.me()
        if predicted is not None and newest_me is not None and self.view_state is not None:
            # My player: the newest STATE's values (HP, carrying, download, stun...) at the predicted
            # position, aiming at the mouse right now. Every overlay is drawn from this one entry,
            # so nothing attached to me lags behind my sprite.
            mouse_x, mouse_y = pygame.mouse.get_pos()
            aim = math.atan2(mouse_y - (predicted[1] - self.camera[1]), mouse_x - (predicted[0] - self.camera[0]))
            mine = dict(newest_me, x=predicted[0], y=predicted[1], aim=aim)
            players = [mine if p["id"] == self.my_id else p for p in self.view_state["players"]]
            self.view_state = dict(self.view_state, players=players)
        drawn_me, me = self.me(self.view_state), self.me()
        focus = (drawn_me["x"], drawn_me["y"]) if drawn_me else (self.renderer.map.width / 2,
                                                                  self.renderer.map.height / 2)
        self.camera = self.renderer.camera_for(focus)
        self.renderer.draw(self.screen, self.camera, self.view_state, self.my_id,
                           walls=self.state["walls"] if self.state else [])   # walls: newest, as prediction uses
        for player, _ in self.renderer.last_hits:
            self.sound.play("hurt" if player["id"] == self.my_id else "hit")
        self.hud.draw(self.screen, me, self.my_name, self.my_team, ping_ms, self.state, self._hint(me),
                      player_count=len(self.scoreboard) or None)
        if self.phase == "MATCH" and pygame.key.get_pressed()[pygame.K_TAB] and not self.chat.typing:
            self.hud.draw_scoreboard(self.screen, self.scoreboard, self.my_id)

    def _hint(self, me: dict[str, Any] | None) -> str | None:
        """A one-line tip about the core objective, based only on what STATE shows."""
        if me is None or not me["alive"]:
            return None
        if me["carrying"] is not None:
            return "You have a data core - bring it to your base!"
        if me["download"] is not None:
            return "Downloading... keep holding E"
        if me.get("hack") is not None:
            return "Hacking the turret... keep holding E"
        enemy = next(t for t in config.TEAMS if t != me["team"])
        tx, ty = self.renderer.map.terminal(enemy)
        if math.hypot(me["x"] - tx, me["y"] - ty) <= config.TERMINAL_RADIUS:
            return "Hold E to download a data core"
        turret = next((t for t in (self.state or {}).get("turrets", []) if t["team"] == enemy), None)
        if turret and not turret["disabled_for"] and \
                math.hypot(me["x"] - turret["x"], me["y"] - turret["y"]) <= config.TURRET_HACK_RADIUS:
            return "Hold E to hack the turret"
        return None

    def show_error(self, message: str) -> None:
        """Show a connection error for a few seconds (or until a key is pressed)."""
        end = time.monotonic() + config.ERROR_SCREEN_SECONDS
        clock = pygame.time.Clock()
        while time.monotonic() < end:
            for event in pygame.event.get():
                if event.type in (pygame.QUIT, pygame.KEYDOWN):
                    return
            self.hud.draw_error(self.screen, message)
            pygame.display.flip()
            clock.tick(config.CLIENT_FPS)


def reconnect_banner(net: NetworkClient) -> str | None:
    """Text for the banner while the network layer is reconnecting."""
    if net.status != "reconnecting":
        return None
    return f"Connection lost - reconnecting... (attempt {net.reconnect_attempt + 1})"


def run_game(net: NetworkClient, welcome: dict[str, Any], name: str, drop_after: float | None = None,
             drop_seconds: float = 5.0) -> int:
    """The pygame loop. Returns the process exit code.

    drop_after: simulate a network drop this many seconds after start (reconnect test).
    """
    pygame.init()
    screen = pygame.display.set_mode((config.SCREEN_WIDTH, config.SCREEN_HEIGHT))
    pygame.display.set_caption(f"Cyber Heist - {name}")
    clock = pygame.time.Clock()
    view = GameView(screen, welcome, name)
    send_interval = 1.0 / config.INPUT_SEND_RATE
    next_send = 0.0
    last_send = time.monotonic()
    exit_code = 0
    drop_at = time.monotonic() + drop_after if drop_after is not None else None
    try:
        running = True
        while running:
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    running = False
                elif view.chat.typing:  # while typing, every key belongs to the chat box
                    text = view.chat.handle_event(event)
                    if text:
                        net.send("CHAT", {"text": text})
                elif event.type == pygame.KEYDOWN:
                    if event.key == pygame.K_ESCAPE:
                        running = False
                    elif event.key == pygame.K_F3:
                        view.show_net = not view.show_net
                    elif event.key == pygame.K_m:
                        view.toggle_mute()
                    elif event.key == pygame.K_F9:
                        net.simulate_drop(drop_seconds)
                    elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                        view.chat.open()
                    else:
                        outgoing = view.lobby_key(event.key)
                        if outgoing:
                            net.send(*outgoing)
            for message in net.poll():
                view.handle(message)
            if net.error:
                view.show_error(net.error)
                exit_code = 2
                break
            now = time.monotonic()
            if drop_at is not None and now >= drop_at:
                net.simulate_drop(drop_seconds)
                drop_at = None
            if now >= next_send and view.phase == "MATCH":
                dx, dy, aim, fire, interact, ability, aim_dist = view.read_input()
                seq = net.send_input(dx, dy, aim, fire, interact, ability, aim_dist)
                view.on_local_fire(fire)
                if seq is not None:
                    view.predictor.apply_input(seq, dx, dy, ability)   # move at once; the server confirms later
                next_send += send_interval                 # steady 20/s without drift...
                if next_send <= now:
                    next_send = now + send_interval        # ...but no burst after a stall
                last_send = now
            view.draw(net.rtt_ms, reconnect_banner(net), (now - last_send) / send_interval,
                      clock.get_time() / 1000.0)
            if view.show_net:
                view.hud.draw_net_panel(screen, view.net_meter.lines(net, view.snapshots, view.predictor,
                                                                     clock.get_fps()))
            pygame.display.flip()
            clock.tick(config.CLIENT_FPS)
    except KeyboardInterrupt:
        log.info("Interrupted, leaving")
    finally:
        net.close("quit")
        pygame.quit()
    return exit_code


def main() -> int:
    """Parse CLI args, connect, then run the game."""
    parser = argparse.ArgumentParser(description="Cyber Heist client")
    parser.add_argument("--host", help="server LAN IP (printed by the server at startup); "
                                       "leave out to pick a server in the LAN browser")
    parser.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    parser.add_argument("--name", required=True, help="your player name (1-16 letters/digits/_/-)")
    parser.add_argument("--discovery-port", type=int, default=config.DISCOVERY_PORT,
                        help="UDP port the LAN browser searches (default 5556)")
    parser.add_argument("--log-file", help="also write the log to this file")
    parser.add_argument("--debug", action="store_true", help="log every PONG")
    parser.add_argument("--session-file", type=Path,
                        help="where to keep the reconnect token (default ~/.cyber_heist/session_<name>.json)")
    parser.add_argument("--no-session-file", action="store_true",
                        help="keep the reconnect token in memory only (a restarted client joins as new)")
    parser.add_argument("--simulate-drop-after", type=float, metavar="SECONDS",
                        help="test: cut the connection this long after start (F9 does it by hand)")
    parser.add_argument("--drop-seconds", type=float, default=5.0,
                        help="test: how long a simulated drop keeps the network down (default 5)")
    args = parser.parse_args()
    setup_logging(args.log_file, args.debug)
    install_interrupt_handlers()
    session = None if args.no_session_file else (args.session_file or default_session_path(args.name))
    browser: ServerBrowser | None = None
    message: str | None = None
    while True:
        host, port = args.host, args.port
        if host is None:  # no --host: let the player pick a LAN server (or type an IP)
            if browser is None:
                pygame.init()
                screen = pygame.display.set_mode((config.SCREEN_WIDTH, config.SCREEN_HEIGHT))
                pygame.display.set_caption(f"Cyber Heist - {args.name}")
                browser = ServerBrowser(screen, args.name, args.discovery_port)
            choice = browser.run(message)
            if choice is None:
                pygame.quit()
                return 0
            host, port = choice
            log.info(f"Server chosen in the browser: {host}:{port}")
        net = NetworkClient(host, port, args.name, log, session_path=session)
        try:
            welcome = net.connect()
        except ConnectionFailed as exc:
            log.error(str(exc))
            if browser is not None:   # back to the browser with the reason shown
                message = str(exc)[:110]
                continue
            print(f"\nERROR: {exc}", file=sys.stderr)
            return 1
        if welcome.get("map") not in MAPS:
            net.close("unknown map")
            problem = f"Server uses map {welcome.get('map')!r}, which this client does not have. Pull the latest code."
            if browser is not None:
                message = problem
                continue
            print(f"\nERROR: {problem}", file=sys.stderr)
            return 1
        break
    return run_game(net, welcome, welcome.get("name", args.name), args.simulate_drop_after, args.drop_seconds)


if __name__ == "__main__":
    sys.exit(main())
