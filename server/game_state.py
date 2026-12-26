"""Authoritative game simulation: lobby, match timer, movement, walls, shooting, data cores.

Phases:  LOBBY --(all READY, countdown)--> MATCH --(timer ends)--> RESULTS --(10 s)--> LOBBY

Reconnect: a player whose connection drops is not removed at once. disconnect_player()
marks them away (out of the world, slot and stats kept); resume_player() brings them
back; after resume_window seconds away they are removed for good.


No networking here. GameState is NOT thread-safe on its own: the server holds
its lock around every call. Anything clients must be told (kills, ...) is put
in `self.outbox`; the server drains it after each call and delivers it.
Time is `self.clock`, advanced only by step(), so tests are deterministic.
"""
from __future__ import annotations

import math
import random
from typing import Any

from common import classes, config
from common.map_data import MAPS, GameMap, load_map
from server.entities import (CORE_CAPTURED, CORE_CARRIED, CORE_DROPPED, CORE_VAULT, Bullet, Core, Emp, Firewall,
                             Outgoing, Player, Turret)
from common.physics import (Motion, Tile, box_tiles, emp_target, firewall_tiles, normalise_direction,
                            segment_circle_t, segment_wall_t, step_motion)


def validate_name(name: Any) -> str | None:
    """Return a reject reason if the player name is unacceptable, else None."""
    if not isinstance(name, str):
        return "bad name: must be text"
    if not config.NAME_MIN_LEN <= len(name) <= config.NAME_MAX_LEN:
        return f"bad name: must be {config.NAME_MIN_LEN}-{config.NAME_MAX_LEN} characters"
    if not set(name) <= config.NAME_ALLOWED_CHARS:
        return "bad name: only letters, digits, _ and - are allowed"
    return None


def is_number(value: Any) -> bool:
    """True for a finite int/float (JSON allows NaN/Infinity, and bool is an int subclass)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def is_int(value: Any) -> bool:
    """True for an int that is not a bool."""
    return isinstance(value, int) and not isinstance(value, bool)


def clean_chat_text(text: Any) -> str | None:
    """Trim a chat message and drop control characters. None if empty, too long or not text."""
    if not isinstance(text, str):
        return None
    cleaned = "".join(ch for ch in text if ch.isprintable()).strip()
    if not cleaned or len(cleaned) > config.CHAT_MAX_LEN:
        return None
    return cleaned


PHASE_LOBBY = "LOBBY"
PHASE_MATCH = "MATCH"
PHASE_RESULTS = "RESULTS"
DRAW = "DRAW"

# MATCH_END reasons
END_TIME = "time"                        # the timer ran out with different scores
END_OVERTIME_CAPTURE = "overtime_capture"  # the first capture in overtime decided it
END_OVERTIME_DRAW = "overtime_draw"      # the overtime cap ran out without a capture
END_ADMIN = "admin"                      # ended from the server admin console

# apply_input verdicts
INPUT_OK = "ok"
INPUT_CLAMPED = "clamped"   # applied, but dx/dy were out of range (suspicious)
INPUT_STALE = "stale"       # ignored: seq_in not newer than the last applied input
INPUT_INVALID = "invalid"   # ignored: missing or wrongly typed fields


def decide_winner(score: dict[str, int]) -> str:
    """The team with more captures, or DRAW on a tie."""
    red, blue = (score[team] for team in config.TEAMS)
    if red == blue:
        return DRAW
    return config.TEAMS[0] if red > blue else config.TEAMS[1]


def mvp_points(p: Player) -> int:
    """Objective play counts most: captures, then returns, then kills."""
    return p.captures * config.MVP_CAPTURE_POINTS + p.returns * config.MVP_RETURN_POINTS + p.kills * config.MVP_KILL_POINTS


def pick_mvp(players: list[Player]) -> Player | None:
    """Most MVP points; ties go to fewer deaths, then the earlier player. None if nobody scored."""
    if not players:
        return None
    best = min(players, key=lambda p: (-mvp_points(p), p.deaths, p.player_id))
    return best if mvp_points(best) > 0 else None


class GameState:
    """Every player and bullet, advanced one tick at a time."""

    def __init__(self, rng: random.Random | None = None, game_map: GameMap | None = None,
                 match_seconds: float = config.MATCH_SECONDS,
                 min_players: int = config.MIN_PLAYERS_TO_START,
                 overtime_seconds: float = config.OVERTIME_SECONDS, map_name: str = config.MAP_NAME) -> None:
        self.map = game_map or load_map(map_name)
        self.map_name = self.map.name or map_name   # the map loaded now (the running or last match's)
        self.server_map = self.map_name             # --map / admin `map`: wins with no votes or on a tie
        self.match_seconds = match_seconds
        self.overtime_seconds = overtime_seconds
        self.overtime = False          # MATCH went past 0:00 on a tie: the next capture wins
        self.min_players = min_players
        self.phase = PHASE_LOBBY
        self.countdown_end: float | None = None   # clock time the lobby countdown finishes
        self.last_countdown_second: int | None = None
        self.match_end_at = 0.0
        self.results_end_at = 0.0
        self.resume_window = config.RESUME_WINDOW
        self.last_match_end: dict[str, Any] | None = None   # resent to players who resume during RESULTS
        self.rng = rng or random.Random()
        self.players: dict[int, Player] = {}
        self.bullets: list[Bullet] = []
        self.emps: list[Emp] = []
        self.firewalls: list[Firewall] = []
        self.next_effect_id = 1        # ids for EMPs and firewalls
        self.input_drops = 0           # INPUTs dropped from full queues (STATS window; server resets it)
        self.tick = 0
        self.clock = 0.0               # simulation seconds
        self.next_player_id = 1
        self.next_bullet_id = 1
        self.outbox: list[Outgoing] = []
        self.cores: dict[int, Core] = {}
        self.turrets: dict[str, Turret] = {}
        self.score = {team: 0 for team in config.TEAMS}
        self.reset_cores()

    def reset_turrets(self) -> None:
        """One active turret per base: on the map's turret pad, or (no pad) TURRET_DISTANCE from the
        terminal toward the map centre. It starts aiming at the map centre."""
        cx, cy = self.map.width / 2, self.map.height / 2
        self.turrets = {}
        for team in config.TEAMS:
            spot = self.map.turret_spot(team)
            if spot is None:
                tx, ty = self.map.terminal(team)
                d = math.hypot(cx - tx, cy - ty) or 1.0
                spot = tx + (cx - tx) / d * config.TURRET_DISTANCE, ty + (cy - ty) / d * config.TURRET_DISTANCE
            x, y = spot
            self.turrets[team] = Turret(team, x, y, aim=math.atan2(cy - y, cx - x))

    def reset_cores(self) -> None:
        """Put CORES_PER_VAULT cores in each team's vault."""
        self.cores = {}
        for team in config.TEAMS:
            tx, ty = self.map.terminal(team)
            for _ in range(config.CORES_PER_VAULT):
                core_id = len(self.cores) + 1
                self.cores[core_id] = Core(core_id, team, tx, ty)

    # ---- messages for the server to deliver ---------------------------------
    def emit(self, msg_type: str, data: dict[str, Any], to_player: int | None = None,
             to_team: str | None = None) -> None:
        """Queue a message for delivery (to everyone unless a player or team is given)."""
        self.outbox.append(Outgoing(msg_type, data, to_player, to_team))

    def drain_outbox(self) -> list[Outgoing]:
        """Hand all queued messages to the caller."""
        out, self.outbox = self.outbox, []
        return out

    # ---- joining and leaving -------------------------------------------------
    def name_taken(self, name: str) -> bool:
        """Names are unique, ignoring case."""
        return any(p.name.lower() == name.lower() for p in self.players.values())

    def unique_name(self, name: str) -> str:
        """`name` if free, else name2, name3, ... (shortened to fit NAME_MAX_LEN)."""
        candidate, n = name, 2
        while self.name_taken(candidate):
            suffix = str(n)
            candidate = name[:config.NAME_MAX_LEN - len(suffix)] + suffix
            n += 1
        return candidate

    def choose_team(self) -> str:
        """Auto-assign (only when a match needs it): the smaller team; a tie is broken at random."""
        counts = self.team_counts()
        fewest = min(counts.values())
        return self.rng.choice([team for team in config.TEAMS if counts[team] == fewest])

    def spawn_point(self, team: str) -> tuple[float, float]:
        """The centre of a random floor tile inside the team's base, never inside a firewall."""
        walls = {tile for w in self.firewalls for tile in w.tiles}
        free = [pt for pt in self.map.spawn_points(team)
                if not walls & set(box_tiles(self.map, pt[0], pt[1], config.PLAYER_RADIUS))]
        return self.rng.choice(free or self.map.spawn_points(team))

    def add_player(self, name: str, team: str | None = None) -> Player:
        """Create a player and return it. In the lobby (or results) they start unassigned and pick a
        team with TEAM_SELECT; a late joiner during a match goes to the smaller team. `team` places
        them directly (used by tests)."""
        if team is None and self.phase == PHASE_MATCH:
            team = self.choose_team()
        x, y = self.spawn_point(team) if team else (self.map.width / 2, self.map.height / 2)
        player = Player(self.next_player_id, name, team, x, y,
                        protected_until=self.clock + config.SPAWN_PROTECTION,
                        hp=classes.max_hp(config.DEFAULT_CLASS))
        self.players[player.player_id] = player
        self.next_player_id += 1
        if self.phase == PHASE_LOBBY:
            self._lobby_changed()
        elif self.phase == PHASE_MATCH:  # late joiner: tell them a match is running
            self.emit("MATCH_START", self._match_start_data(), to_player=player.player_id)
        return player

    def disconnect_player(self, player_id: int) -> Player | None:
        """Connection lost: keep the slot (team, stats, name) but take the player out of the world."""
        p = self.players.get(player_id)
        if p is None or not p.connected:
            return p
        if p.carrying is not None:
            self._drop(p)               # a carried core drops when its carrier disconnects
        if p.download is not None:
            self._cancel_download(p, "disconnected")
        p.hack = None
        p.connected, p.away_since = False, self.clock
        p.ready = False
        p.dx = p.dy = 0.0
        p.fire = p.interact = p.ability = False
        self.emit("EVENT", {"kind": "disconnect", "player_id": p.player_id, "name": p.name,
                            "team": p.team, "hold_seconds": self.resume_window})
        if self.phase == PHASE_LOBBY:
            self._lobby_changed()
        return p

    def resume_player(self, player_id: int) -> Player | None:
        """The same player is back (valid token): rejoin the world and catch up on the phase."""
        p = self.players.get(player_id)
        if p is None:
            return None
        was_away = not p.connected
        away_seconds = round(self.clock - p.away_since, 1) if was_away else 0.0
        p.connected = True
        p.last_input_seq = p.last_applied_seq = 0   # the new connection counts inputs from zero again
        p.inputs.clear()
        if was_away and self.phase == PHASE_MATCH:
            self._respawn(p)            # safe restart in their own base, with spawn protection
        self.emit("EVENT", {"kind": "reconnect", "player_id": p.player_id, "name": p.name,
                            "team": p.team, "away_seconds": away_seconds})
        if self.phase == PHASE_LOBBY:
            self._lobby_changed()
        elif self.phase == PHASE_MATCH:
            self.emit("MATCH_START", self._match_start_data(), to_player=player_id)
        elif self.last_match_end is not None:
            self.emit("MATCH_END", self.last_match_end, to_player=player_id)
        return p

    def _expire_held_slots(self) -> None:
        """Remove players who stayed away longer than the resume window."""
        for p in list(self.players.values()):
            if not p.connected and self.clock - p.away_since >= self.resume_window:
                self.remove_player(p.player_id)
                self.emit("EVENT", {"kind": "leave", "player_id": p.player_id, "name": p.name, "team": p.team,
                                    "reason": f"did not reconnect within {self.resume_window:.0f} s"})

    def connected_players(self) -> list[Player]:
        return [p for p in self.players.values() if p.connected]

    def remove_player(self, player_id: int) -> Player | None:
        """Remove a player (if present) and return it. A carried core is dropped where they stood."""
        player = self.players.pop(player_id, None)
        if player is None:
            return None
        if player.carrying is not None:
            self._drop(player)
        if self.phase == PHASE_LOBBY:
            self._lobby_changed()
        elif self.phase == PHASE_MATCH and not self.players:
            self._to_lobby()  # everyone left (and every held slot expired): abandon the match
        return player

    # ---- lobby -----------------------------------------------------------------
    def team_counts(self) -> dict[str, int]:
        """Players per team (unassigned players are not counted)."""
        counts = {team: 0 for team in config.TEAMS}
        for p in self.players.values():
            if p.team is not None:
                counts[p.team] += 1
        return counts

    def set_ready(self, player_id: int, ready: bool) -> None:
        """READY toggle (lobby only)."""
        player = self.players.get(player_id)
        if player is None or self.phase != PHASE_LOBBY:
            return
        if ready and player.team is None:
            self._notice(player_id, "Pick a team first: press 1 (RED) or 2 (BLUE)")
            return
        player.ready = ready
        self._lobby_changed()

    def select_team(self, player_id: int, team: str) -> None:
        """TEAM_SELECT (lobby only). Refused with a notice if it would unbalance the teams."""
        player = self.players.get(player_id)
        if player is None or player.team == team:
            return
        if self.phase != PHASE_LOBBY:
            self._notice(player_id, "You can only change team in the lobby")
            return
        counts = self.team_counts()
        if player.team is not None:
            counts[player.team] -= 1
        counts[team] += 1
        if counts[team] - counts[self.enemy_of(team)] > config.MAX_TEAM_IMBALANCE:
            self._notice(player_id, f"{team} is full - teams must stay balanced")
            return
        player.team = team
        player.x, player.y = self.spawn_point(team)
        self._lobby_changed()

    def select_class(self, player_id: int, player_class: str) -> None:
        """The class half of TEAM_SELECT (lobby only; the server already checked it is a known class)."""
        player = self.players.get(player_id)
        if player is None or player.player_class == player_class:
            return
        if self.phase != PHASE_LOBBY:
            self._notice(player_id, "You can only change class in the lobby")
            return
        player.player_class = player_class
        player.hp = classes.max_hp(player_class)
        self._lobby_changed()

    # ---- maps ----------------------------------------------------------------------
    def vote_map(self, player_id: int, map_name: str | None) -> bool:
        """MAP_VOTE (lobby only): a known map id, or None to withdraw. False (with a notice) if refused."""
        player = self.players.get(player_id)
        if player is None:
            return False
        if map_name is not None and map_name not in MAPS:
            self._notice(player_id, f"Unknown map {map_name[:20]!r}")
            return False
        if self.phase != PHASE_LOBBY:
            self._notice(player_id, "You can only vote for a map in the lobby")
            return False
        if player.map_vote != map_name:
            player.map_vote = map_name
            self.emit("LOBBY", self.lobby_data())     # a vote doesn't touch READY or the countdown
        return True

    def map_votes(self) -> dict[str, int]:
        """Votes per map from connected players (every map listed, 0 if nobody voted for it)."""
        votes = {name: 0 for name in MAPS}
        for p in self.connected_players():
            if p.map_vote in votes:
                votes[p.map_vote] += 1
        return votes

    def lobby_map(self) -> str:
        """The map a match would use now: most votes; no votes or a tie with the server map -> server map;
        another tie -> the first tied map in MAPS order."""
        votes = self.map_votes()
        best = max(votes.values())
        tied = [name for name, n in votes.items() if n == best]
        if best == 0 or self.server_map in tied:
            return self.server_map
        return tied[0]

    def set_server_map(self, map_name: str) -> str | None:
        """Admin `map <id>`: the new server map; clears every vote. Returns a problem, or None."""
        if map_name not in MAPS:
            return f"unknown map {map_name!r}"
        self.server_map = map_name
        for p in self.players.values():
            p.map_vote = None
        if self.phase == PHASE_LOBBY:
            self.emit("LOBBY", self.lobby_data())
        return None

    def _load_match_map(self) -> None:
        """At match start: load the lobby's pick (if it isn't loaded already) and clear the votes."""
        name = self.lobby_map()
        if name != self.map_name:
            self.map, self.map_name = load_map(name), name
        for p in self.players.values():
            p.map_vote = None

    def chat(self, player_id: int, text: Any) -> bool:
        """Team chat: deliver the message to the sender's team only. False if the text is invalid."""
        player = self.players.get(player_id)
        cleaned = clean_chat_text(text)
        if player is None or cleaned is None:
            return False
        if player.team is None:
            self._notice(player_id, "Pick a team first: chat goes to your team only")
            return True
        self.emit("CHAT", {"team": player.team, "sender": player.name, "sender_id": player.player_id,
                           "text": cleaned}, to_team=player.team)
        return True

    def server_chat(self, text: Any) -> str | None:
        """Admin `say`: a CHAT to every player from SERVER. Returns the cleaned text, or None if invalid."""
        cleaned = clean_chat_text(text)
        if cleaned is not None:
            self.emit("CHAT", {"team": None, "sender": "SERVER", "sender_id": None, "text": cleaned})
        return cleaned

    # ---- admin console -------------------------------------------------------------
    def force_start(self) -> str | None:
        """Admin `start`: begin a match now (no READY needed). Returns why not, or None if started."""
        if self.phase == PHASE_MATCH:
            return "a match is already running"
        if not self.connected_players():
            return "no connected players"
        self.start_match()        # also puts unassigned players on the smaller team
        return None

    def force_end(self) -> str | None:
        """Admin `end`: finish the running match now (MATCH_END reason "admin")."""
        if self.phase != PHASE_MATCH:
            return "no match is running"
        self.end_match(END_ADMIN)
        return None

    def _notice(self, player_id: int, text: str) -> None:
        self.emit("EVENT", {"kind": "notice", "text": text}, to_player=player_id)

    def can_start(self) -> bool:
        """Enough connected players, both teams used, everyone connected is READY (held slots don't block)."""
        active = self.connected_players()
        counts = {team: sum(p.team == team for p in active) for team in config.TEAMS}
        return (len(active) >= self.min_players and all(counts.values())
                and all(p.ready and p.team is not None for p in active))

    def _lobby_changed(self) -> None:
        """Start or cancel the countdown, then tell everyone the new lobby state."""
        if self.can_start():
            if self.countdown_end is None:
                self.countdown_end = self.clock + config.LOBBY_COUNTDOWN
        else:
            self.countdown_end = None
        self.emit("LOBBY", self.lobby_data())

    def lobby_data(self) -> dict[str, Any]:
        countdown = None if self.countdown_end is None else round(max(0.0, self.countdown_end - self.clock), 1)
        return {"players": [{"id": p.player_id, "name": p.name, "team": p.team, "class": p.player_class,
                             "ready": p.ready, "connected": p.connected, "vote": p.map_vote}
                            for p in self.players.values()],
                "countdown": countdown, "min_players": self.min_players,
                "map": self.lobby_map(), "maps": list(MAPS), "votes": self.map_votes()}

    def _update_lobby(self) -> None:
        """Run the countdown: LOBBY once per second, then start the match."""
        if self.countdown_end is None:
            return
        if self.clock >= self.countdown_end:
            self.start_match()
            return
        whole = math.ceil(self.countdown_end - self.clock)
        if whole != self.last_countdown_second:
            self.last_countdown_second = whole
            self.emit("LOBBY", self.lobby_data())

    # ---- match flow --------------------------------------------------------------
    def start_match(self) -> None:
        """Reset the world and everyone's stats, spawn all players in their bases, start the timer."""
        self.phase = PHASE_MATCH
        self.countdown_end = self.last_countdown_second = None
        self.match_end_at = self.clock + self.match_seconds
        self.overtime = False
        self.score = {team: 0 for team in config.TEAMS}
        self.bullets, self.emps, self.firewalls = [], [], []
        self.clear_input_queues()
        self._load_match_map()
        self.reset_cores()
        self.reset_turrets()
        for p in self.players.values():
            if p.team is None:      # only a held (disconnected) slot can still be unassigned here
                p.team = self.choose_team()
            p.kills = p.deaths = p.captures = p.returns = 0
            p.carrying, p.download, p.hack = None, None, None
            p.fire = p.interact = p.ability = False
            self._respawn(p)
        self.emit("MATCH_START", self._match_start_data())

    def _match_start_data(self) -> dict[str, Any]:
        return {"duration": self.match_seconds, "time_left": round(self.time_left(), 1), "overtime": self.overtime,
                "map": self.map_name,
                "players": [{"id": p.player_id, "name": p.name, "team": p.team, "class": p.player_class}
                            for p in self.players.values()],
                "cores_per_vault": config.CORES_PER_VAULT}

    def time_left(self) -> float:
        return max(0.0, self.match_end_at - self.clock) if self.phase == PHASE_MATCH else 0.0

    def end_match(self, reason: str = END_TIME) -> None:
        """The match is decided: freeze play, announce winner and MVP, show results."""
        self.phase = PHASE_RESULTS
        self.results_end_at = self.clock + config.RESULTS_SECONDS
        self.bullets, self.emps, self.firewalls = [], [], []
        self.clear_input_queues()
        mvp = pick_mvp(list(self.players.values()))
        self.last_match_end = {
            "winner": decide_winner(self.score),
            "reason": reason,
            "score": dict(self.score),
            "mvp": None if mvp is None else {"id": mvp.player_id, "name": mvp.name, "team": mvp.team},
            "players": [{"id": p.player_id, "name": p.name, "team": p.team, "kills": p.kills,
                         "deaths": p.deaths, "captures": p.captures, "returns": p.returns}
                        for p in self.players.values()],
            "results_seconds": config.RESULTS_SECONDS,
        }
        self.emit("MATCH_END", self.last_match_end)

    def _to_lobby(self) -> None:
        """Back to the lobby: everyone must READY again."""
        self.phase = PHASE_LOBBY
        self.bullets, self.emps, self.firewalls = [], [], []
        self.clear_input_queues()
        for p in self.players.values():
            p.ready = False
            p.carrying, p.download = None, None
        self.reset_cores()
        self._lobby_changed()

    # ---- input -----------------------------------------------------------------
    def apply_input(self, player_id: int, data: dict[str, Any]) -> str:
        """Validate an INPUT and put it in the player's queue. Returns an INPUT_* verdict.

        Nothing moves here: each tick takes exactly one INPUT from the queue (_take_input),
        so two INPUTs that arrive inside one tick are applied over two ticks, like the client
        predicted them. A full queue drops its oldest INPUT, so latency can't build up.

        The client only sends a direction and buttons, so it cannot cheat on speed, fire
        rate or interact range: the simulation applies PLAYER_SPEED, FIRE_COOLDOWN and
        TERMINAL_RADIUS itself. What is checked here is the shape of the message.
        """
        player = self.players.get(player_id)
        seq_in, dx, dy, aim = data.get("seq_in"), data.get("dx"), data.get("dy"), data.get("aim_angle")
        fire, interact = data.get("fire"), data.get("interact")
        if player is None or not is_int(seq_in) or not all(is_number(v) for v in (dx, dy, aim)):
            return INPUT_INVALID
        ability, aim_dist = data.get("ability", False), data.get("aim_dist", config.EMP_RANGE)
        if not isinstance(fire, bool) or not isinstance(interact, bool) or not isinstance(ability, bool):
            return INPUT_INVALID
        if not is_number(aim_dist) or aim_dist < 0:
            return INPUT_INVALID
        if seq_in <= player.last_input_seq:
            return INPUT_STALE  # older than an input we already applied (replay or reordering)
        verdict = INPUT_OK
        if abs(dx) > 1.0 or abs(dy) > 1.0:
            verdict = INPUT_CLAMPED  # a normal client never sends this: a speed-hack attempt
        player.last_input_seq = seq_in
        if self.phase != PHASE_MATCH:
            return verdict            # valid, but nothing simulates outside a match: don't queue it
        dx, dy = normalise_direction(dx, dy)  # also: diagonal no faster than straight
        player.inputs.append({"seq": seq_in, "dx": dx, "dy": dy, "aim": math.remainder(aim, math.tau),
                              "fire": fire, "interact": interact, "ability": ability, "aim_dist": aim_dist})
        if len(player.inputs) > config.INPUT_QUEUE_MAX:
            player.inputs.popleft()   # drop the oldest: keep the newest intent, don't add latency
            player.input_drops += 1
            self.input_drops += 1
        return verdict

    def _take_input(self, p: Player) -> bool:
        """Apply the oldest queued INPUT to the player. False if the queue was empty."""
        if not p.inputs:
            return False
        inp = p.inputs.popleft()
        p.dx, p.dy, p.aim, p.aim_dist = inp["dx"], inp["dy"], inp["aim"], inp["aim_dist"]
        p.fire, p.interact, p.ability = inp["fire"], inp["interact"], inp["ability"]
        p.last_applied_seq = inp["seq"]
        return True

    def clear_input_queues(self) -> None:
        """Forget waiting INPUTs (phase change): a new phase starts from fresh inputs."""
        for p in self.players.values():
            p.inputs.clear()

    # ---- simulation ------------------------------------------------------------
    def step(self, dt: float) -> None:
        """Advance the game by dt seconds (only MATCH simulates the world)."""
        self.clock += dt
        self.tick += 1
        self._expire_held_slots()
        if self.phase == PHASE_LOBBY:
            self._update_lobby()
        elif self.phase == PHASE_RESULTS:
            if self.clock >= self.results_end_at:
                self._to_lobby()
        elif self.phase == PHASE_MATCH:
            blocked = self.blocked_tiles()          # the same firewall tiles for everyone this tick
            requests: list[tuple[Player, bool]] = []
            for player in list(self.players.values()):
                self._update_player(player, dt, blocked, requests)
            self._update_bullets(dt, blocked)
            self._update_emps(dt, blocked)
            self._update_turrets(blocked)
            self._use_abilities(requests)           # EMP throws and new walls: after everyone moved
            self._update_cores()            # a capture in overtime ends the match right here
            if self.phase == PHASE_MATCH and self.clock >= self.match_end_at:
                self._timer_ran_out()

    def _timer_ran_out(self) -> None:
        """0:00. A tie goes to overtime (once); otherwise, or after overtime, the match ends."""
        if self.overtime:
            self.end_match(END_OVERTIME_DRAW)
        elif decide_winner(self.score) == DRAW:
            self.overtime = True
            self.match_end_at = self.clock + self.overtime_seconds
            self.emit("EVENT", {"kind": "overtime", "seconds": self.overtime_seconds, "score": dict(self.score)})
        else:
            self.end_match(END_TIME)

    def _update_player(self, p: Player, dt: float, blocked: frozenset[Tile],
                       requests: list[tuple[Player, bool]]) -> None:
        if not p.connected:   # away players are frozen out of the world
            return
        fresh = self._take_input(p)   # exactly one INPUT per tick (dead players use it up too)
        if not p.alive:
            if self.clock >= p.respawn_at:
                self._respawn(p)
            return
        stunned = p.stun_ticks > 0
        pressed = False
        if fresh:
            # Movement, dash, cooldown and stun advance once per INPUT, exactly like the client's
            # replay. On a tick without an INPUT they stay frozen, so prediction still matches.
            motion = step_motion(self.map, Motion(p.x, p.y, p.dash_ticks, p.ability_cooldown, p.stun_ticks),
                                 p.dx, p.dy, p.ability, p.player_class, p.carrying is not None, dt,
                                 blocked)                   # the same function predicts on the client
            p.x, p.y = motion.x, motion.y
            p.dash_ticks, p.ability_cooldown, p.stun_ticks = (motion.dash_ticks, motion.ability_cooldown,
                                                              motion.stun_ticks)
            if p.carrying is not None:  # the core travels with its carrier
                core = self.cores[p.carrying]
                core.x, core.y = p.x, p.y
            pressed = p.ability and not p.ability_was
            p.ability_was = p.ability
        if stunned:                 # EMP: no shooting, no Q, no E this tick (and a turret hack resets)
            p.hack = None
            return
        # Held actions keep their last state on a tick without an INPUT: fire and E (download).
        if p.fire and self.clock >= p.next_fire_at:  # server-side fire cooldown
            self._fire(p)
        self._update_download(p, dt)
        self._update_hack(p, dt)
        if fresh and p.ability and p.ability_cooldown == 0 and classes.ability(p.player_class) in (
                classes.EMP, classes.FIREWALL):
            requests.append((p, pressed))

    # ---- abilities: EMP and firewall ----------------------------------------------
    def blocked_tiles(self) -> frozenset[Tile]:
        """Firewall tiles that block on this tick; expired walls are removed."""
        self.firewalls = [w for w in self.firewalls if w.until_tick > self.tick]
        return frozenset(tile for w in self.firewalls for tile in w.tiles)

    def _use_abilities(self, requests: list[tuple[Player, bool]]) -> None:
        for p, pressed in requests:
            if classes.ability(p.player_class) == classes.EMP:
                self._throw_emp(p)
            else:
                self._place_firewall(p, pressed)

    def _throw_emp(self, p: Player) -> None:
        """Hacker Q: an EMP flies toward the mouse and bursts where it lands (or at a wall)."""
        tx, ty = emp_target(p.x, p.y, p.aim, p.aim_dist)
        flight = math.hypot(tx - p.x, ty - p.y)
        ticks = max(1, math.ceil(flight / (config.EMP_SPEED * config.TICK_INTERVAL)))
        seconds = ticks * config.TICK_INTERVAL
        self.emps.append(Emp(self.next_effect_id, p.player_id, p.team, p.x, p.y,
                             (tx - p.x) / seconds, (ty - p.y) / seconds, ticks))
        self.next_effect_id += 1
        p.ability_cooldown = classes.EMP_COOLDOWN_TICKS

    def _update_emps(self, dt: float, blocked: frozenset[Tile]) -> None:
        """Move EMPs; one bursts when its flight time is over or it reaches a wall or firewall."""
        flying = []
        for e in self.emps:
            nx, ny = e.x + e.vx * dt, e.y + e.vy * dt
            wall_t = segment_wall_t(self.map, e.x, e.y, nx, ny, blocked=blocked)
            if wall_t is not None:
                e.x, e.y = e.x + (nx - e.x) * wall_t, e.y + (ny - e.y) * wall_t
                self._burst(e)
                continue
            e.x, e.y, e.ticks_left = nx, ny, e.ticks_left - 1
            if e.ticks_left <= 0:
                self._burst(e)
            else:
                flying.append(e)
        self.emps = flying

    def _burst(self, e: Emp) -> None:
        """Stun every enemy in range and cancel their downloads."""
        stunned = []
        for p in self.players.values():
            if p.team == e.team or not (p.alive and p.connected) or self.clock < p.protected_until:
                continue
            if math.hypot(p.x - e.x, p.y - e.y) > config.EMP_RADIUS:
                continue
            p.stun_ticks, p.dash_ticks = classes.EMP_STUN_TICKS, 0
            if p.download is not None:
                self._cancel_download(p, "emp")
            stunned.append(p.name)
        owner = self.players.get(e.owner_id)
        self.emit("EVENT", {"kind": "emp", "id": e.emp_id, "x": round(e.x, 1), "y": round(e.y, 1),
                            "radius": config.EMP_RADIUS, "team": e.team, "by_id": e.owner_id,
                            "by": owner.name if owner else None, "stunned": stunned})

    def _place_firewall(self, p: Player, pressed: bool) -> None:
        """Enforcer Q: a line of wall tiles in front, if every tile is free floor with nobody on it."""
        tiles = firewall_tiles(self.map, p.x, p.y, p.aim)
        problem = self._firewall_problem(tiles)
        if problem:
            if pressed:             # once per Q press, not every tick it is held
                self._notice(p.player_id, f"Can't place a firewall there ({problem})")
            return
        wall = Firewall(self.next_effect_id, p.player_id, p.team, tuple(tiles),
                        self.tick + 1 + classes.FIREWALL_TICKS)   # blocks from the next tick on
        self.firewalls.append(wall)
        self.next_effect_id += 1
        p.ability_cooldown = classes.FIREWALL_COOLDOWN_TICKS
        self.emit("EVENT", {"kind": "firewall", "id": wall.wall_id, "team": p.team, "by_id": p.player_id,
                            "by": p.name, "tiles": [list(t) for t in tiles], "seconds": config.FIREWALL_SECONDS})

    def _firewall_problem(self, tiles: list[Tile]) -> str | None:
        """Why a firewall can't go on these tiles, or None if it can."""
        taken = {tile for w in self.firewalls for tile in w.tiles}
        for tile in tiles:
            if self.map.is_solid_tile(*tile):    # also true outside the map
                return "wall"
            if tile in taken:
                return "another firewall"
        for other in self.players.values():
            if other.alive and other.connected and set(box_tiles(self.map, other.x, other.y,
                                                                  config.PLAYER_RADIUS)) & set(tiles):
                return "a player is in the way"
        return None

    # ---- data cores ------------------------------------------------------------
    @staticmethod
    def enemy_of(team: str) -> str:
        return config.TEAMS[1] if team == config.TEAMS[0] else config.TEAMS[0]

    def vault_core(self, team: str) -> Core | None:
        """A core still sitting in the team's vault, or None if the vault is empty."""
        return next((c for c in self.cores.values() if c.team == team and c.state == CORE_VAULT), None)

    def _update_download(self, p: Player, dt: float) -> None:
        """Hold E on the enemy terminal for the class's download time to take one of their cores."""
        enemy = self.enemy_of(p.team)
        tx, ty = self.map.terminal(enemy)
        in_range = math.hypot(p.x - tx, p.y - ty) <= config.TERMINAL_RADIUS
        core = self.vault_core(enemy)
        if not (p.interact and in_range and core is not None and p.carrying is None):
            if p.download is not None:
                reason = "released" if not p.interact else "moved" if not in_range else "unavailable"
                self._cancel_download(p, reason)
            return
        if p.download is None:
            p.download = 0.0
            self.emit("EVENT", {"kind": "download_start", "player_id": p.player_id, "name": p.name,
                                "core_id": core.core_id})
        p.download += dt
        if p.download >= classes.download_seconds(p.player_class):
            p.download = None
            self._pick_up(p, core)

    def _cancel_download(self, p: Player, reason: str) -> None:
        p.download = None
        self.emit("EVENT", {"kind": "download_cancel", "player_id": p.player_id, "name": p.name, "reason": reason})

    def _pick_up(self, p: Player, core: Core) -> None:
        core.state, core.carrier_id = CORE_CARRIED, p.player_id
        core.x, core.y = p.x, p.y
        p.carrying = core.core_id
        self.emit("EVENT", {"kind": "pickup", "player_id": p.player_id, "name": p.name,
                            "core_id": core.core_id, "core_team": core.team})

    def _update_cores(self) -> None:
        """Drive each core's state machine (see PROTOCOL.md / the M2 plan)."""
        for core in self.cores.values():
            if self.phase != PHASE_MATCH:   # an overtime capture just ended the match
                return
            if core.state == CORE_CARRIED:
                carrier = self.players[core.carrier_id]
                if self.map.in_base(carrier.team, carrier.x, carrier.y):
                    self._capture(carrier, core)
            elif core.state == CORE_DROPPED:
                self._update_dropped(core)
            elif core.state == CORE_CAPTURED and self.clock >= core.respawn_at:
                core.state = CORE_VAULT
                core.x, core.y = self.map.terminal(core.team)
                self.emit("EVENT", {"kind": "core_respawn", "core_id": core.core_id, "core_team": core.team})

    def _update_dropped(self, core: Core) -> None:
        """A dropped core auto-returns after a while; otherwise the first player touching it acts."""
        if self.clock - core.dropped_at >= config.CORE_AUTO_RETURN:
            self._return_to_vault(core, by=None)
            return
        for p in self.players.values():
            if not (p.alive and p.connected) or math.hypot(p.x - core.x, p.y - core.y) > config.CORE_PICKUP_RADIUS:
                continue
            if p.team == core.team:          # a defender touches it: back to the vault
                p.returns += 1
                self._return_to_vault(core, by=p)
                return
            if p.carrying is None:           # an attacker touches it: picks it up
                self._pick_up(p, core)
                return

    def _drop(self, carrier: Player) -> None:
        """The carrier died or left: the core falls where they stood."""
        core = self.cores[carrier.carrying]
        carrier.carrying = None
        core.state, core.carrier_id = CORE_DROPPED, None
        core.x, core.y, core.dropped_at = carrier.x, carrier.y, self.clock
        self.emit("EVENT", {"kind": "drop", "player_id": carrier.player_id, "name": carrier.name,
                            "core_id": core.core_id, "x": round(core.x, 1), "y": round(core.y, 1)})

    def _capture(self, carrier: Player, core: Core) -> None:
        """Delivered to the carrier's own base: +1 score; the core respawns in its vault later."""
        self.score[carrier.team] += 1
        carrier.captures += 1
        carrier.carrying = None
        core.state, core.carrier_id = CORE_CAPTURED, None
        core.x, core.y = self.map.terminal(core.team)
        core.respawn_at = self.clock + config.CORE_RESPAWN_SECONDS
        self.emit("EVENT", {"kind": "capture", "player_id": carrier.player_id, "name": carrier.name,
                            "team": carrier.team, "core_id": core.core_id, "core_team": core.team,
                            "score": dict(self.score)})
        if self.overtime:           # golden goal: the first capture in overtime wins
            self.end_match(END_OVERTIME_CAPTURE)

    def _return_to_vault(self, core: Core, by: Player | None) -> None:
        """Send a core home (by = the defender who touched it, None = automatic)."""
        if core.carrier_id is not None and core.carrier_id in self.players:
            self.players[core.carrier_id].carrying = None
        core.state, core.carrier_id = CORE_VAULT, None
        core.x, core.y = self.map.terminal(core.team)
        self.emit("EVENT", {"kind": "return", "core_id": core.core_id, "core_team": core.team,
                            "by": by.name if by else None})

    # ---- combat ----------------------------------------------------------------
    def _fire(self, p: Player) -> None:
        """Spawn a bullet at the player's centre, flying along the aim angle."""
        vx = math.cos(p.aim) * config.BULLET_SPEED
        vy = math.sin(p.aim) * config.BULLET_SPEED
        self.bullets.append(Bullet(self.next_bullet_id, p.player_id, p.team, p.x, p.y, vx, vy))
        self.next_bullet_id += 1
        p.next_fire_at = self.clock + config.FIRE_COOLDOWN

    def _update_bullets(self, dt: float, blocked: frozenset[Tile] = frozenset()) -> None:
        """Move each bullet along its path; the first wall or enemy on that path stops it."""
        survivors = []
        for b in self.bullets:
            nx, ny = b.x + b.vx * dt, b.y + b.vy * dt
            wall_t = segment_wall_t(self.map, b.x, b.y, nx, ny, blocked=blocked)
            victim, nearest_t = None, (wall_t if wall_t is not None else 1.0)
            for p in self.players.values():
                if not (p.alive and p.connected) or p.player_id == b.owner_id:
                    continue
                if p.team == b.team and not config.FRIENDLY_FIRE:
                    continue
                t = segment_circle_t(b.x, b.y, nx, ny, p.x, p.y, config.PLAYER_RADIUS + config.BULLET_RADIUS)
                if t is not None and t <= nearest_t:
                    victim, nearest_t = p, t
            if victim is not None:
                turret = b.team if b.kind == "turret" else None
                self.damage(victim, b.damage, None if turret else b.owner_id, turret)
            elif wall_t is None:
                b.x, b.y, b.age = nx, ny, b.age + dt
                if b.age < b.lifetime:
                    survivors.append(b)
        self.bullets = survivors

    def damage(self, victim: Player, amount: int, attacker_id: int | None, turret: str | None = None) -> None:
        """Apply damage (ignored during spawn protection); kill at 0 HP. `turret` = the shooting turret's team."""
        if not victim.alive or self.clock < victim.protected_until:
            return
        victim.hp = max(0, victim.hp - amount)
        victim.hack = None               # taking damage interrupts a turret hack...
        if victim.download is not None:  # ...and a download
            self._cancel_download(victim, "damage")
        if victim.hp == 0:
            self._kill(victim, self.players.get(attacker_id) if attacker_id is not None else None, turret)

    def _kill(self, victim: Player, killer: Player | None, turret: str | None = None) -> None:
        victim.alive = False
        victim.hack = None
        victim.deaths += 1
        victim.respawn_at = self.clock + config.RESPAWN_SECONDS
        victim.dx = victim.dy = 0.0
        victim.fire = victim.interact = False
        if killer is not None:
            killer.kills += 1
        if victim.carrying is not None:
            self._drop(victim)
        self.emit("EVENT", {
            "kind": "kill",
            "killer_id": killer.player_id if killer else None,
            "killer": killer.name if killer else None,
            "victim_id": victim.player_id,
            "victim": victim.name,
            "team": killer.team if killer else None,
            "turret": turret,
        })

    # ---- base turrets ---------------------------------------------------------------------
    def _update_turrets(self, blocked: frozenset[Tile]) -> None:
        """Each active turret aims at its nearest intruder and fires a slow shot every interval."""
        for t in self.turrets.values():
            if t.offline:
                if self.clock < t.disabled_until:
                    continue
                t.offline = False
                self.emit("EVENT", {"kind": "turret_online", "team": t.team})
            target = self._turret_target(t, blocked)
            if target is None:
                continue
            t.aim = math.atan2(target.y - t.y, target.x - t.x)
            if self.clock >= t.next_fire_at:
                self._turret_fire(t)

    def _turret_target(self, t: Turret, blocked: frozenset[Tile]) -> Player | None:
        """The nearest enemy inside this turret's base, in range (outside its blind spot) and in line of sight."""
        best, best_d = None, config.TURRET_RANGE
        for p in self.players.values():
            if p.team == t.team or not (p.alive and p.connected) or self.clock < p.protected_until:
                continue
            d = math.hypot(p.x - t.x, p.y - t.y)
            if config.TURRET_BLIND_RADIUS < d <= best_d and self.map.in_base(t.team, p.x, p.y) and segment_wall_t(
                    self.map, t.x, t.y, p.x, p.y, step=config.FOG_LOS_STEP, blocked=blocked) is None:
                best, best_d = p, d
        return best

    def _turret_fire(self, t: Turret) -> None:
        dx, dy = math.cos(t.aim), math.sin(t.aim)
        self.bullets.append(Bullet(self.next_bullet_id, 0, t.team,
                                   t.x + dx * config.TURRET_RADIUS, t.y + dy * config.TURRET_RADIUS,
                                   dx * config.TURRET_BULLET_SPEED, dy * config.TURRET_BULLET_SPEED,
                                   damage=config.TURRET_DAMAGE,
                                   lifetime=config.TURRET_BULLET_RANGE / config.TURRET_BULLET_SPEED, kind="turret"))
        self.next_bullet_id += 1
        t.next_fire_at = self.clock + config.TURRET_FIRE_INTERVAL

    def _update_hack(self, p: Player, dt: float) -> None:
        """Hold E next to the enemy turret for TURRET_HACK_SECONDS to switch it off."""
        turret = self.turrets.get(self.enemy_of(p.team)) if p.team else None
        if (turret is None or turret.offline or not p.interact
                or math.hypot(p.x - turret.x, p.y - turret.y) > config.TURRET_HACK_RADIUS):
            p.hack = None
            return
        p.hack = (p.hack or 0.0) + dt
        if p.hack >= config.TURRET_HACK_SECONDS:
            p.hack = None
            turret.offline, turret.disabled_until = True, self.clock + config.TURRET_DISABLE_SECONDS
            self.emit("EVENT", {"kind": "turret_hacked", "team": turret.team, "by_id": p.player_id, "by": p.name,
                                "seconds": config.TURRET_DISABLE_SECONDS})

    def _respawn(self, p: Player) -> None:
        """Back to full HP at a random spot in the player's own base, briefly protected."""
        p.x, p.y = self.spawn_point(p.team)
        p.hp = classes.max_hp(p.player_class)
        p.alive = True
        p.dash_ticks = p.ability_cooldown = p.stun_ticks = 0
        p.protected_until = self.clock + config.SPAWN_PROTECTION

    def scoreboard(self) -> list[dict[str, Any]]:
        """Every player's match stats for SCOREBOARD (the server adds each client's ping)."""
        return [{"id": p.player_id, "name": p.name, "team": p.team, "class": p.player_class,
                 "kills": p.kills, "deaths": p.deaths, "captures": p.captures, "returns": p.returns,
                 "connected": p.connected} for p in self.players.values()]

    # ---- fog of war -----------------------------------------------------------------
    def visible_player_ids(self, team: str | None) -> set[int]:
        """Who `team` may see: its own players, carriers, and enemies a viewer sees (range + line of sight)."""
        viewers = [p for p in self.players.values() if p.team == team and p.alive and p.connected]
        blocked = frozenset(tile for w in self.firewalls if w.until_tick > self.tick for tile in w.tiles)
        visible = set()
        for p in self.players.values():
            if p.team == team or (p.carrying is not None and p.connected):
                visible.add(p.player_id)
            elif p.connected and any(self._sees(v, p, blocked) for v in viewers):
                visible.add(p.player_id)
        return visible

    def _sees(self, viewer: Player, target: Player, blocked: frozenset[Tile]) -> bool:
        if math.hypot(target.x - viewer.x, target.y - viewer.y) > config.VISION_RANGE:
            return False      # cheap test first; most pairs stop here
        return segment_wall_t(self.map, viewer.x, viewer.y, target.x, target.y,
                              step=config.FOG_LOS_STEP, blocked=blocked) is None

    def fog_view(self, snapshot: dict[str, Any], team: str | None) -> dict[str, Any]:
        """The part of a snapshot that `team` may see (fog of war, applied on the server)."""
        visible = self.visible_player_ids(team)
        viewers = [(p.x, p.y) for p in self.players.values() if p.team == team and p.alive and p.connected]

        def near(item: dict[str, Any]) -> bool:   # own shots always; enemy shots near a viewer
            return item["team"] == team or any(
                math.hypot(item["x"] - x, item["y"] - y) <= config.VISION_RANGE for x, y in viewers)

        return {**snapshot,
                "players": [p for p in snapshot["players"] if p["id"] in visible],
                "bullets": [b for b in snapshot["bullets"] if near(b)],
                "emps": [e for e in snapshot["emps"] if near(e)]}

    def snapshot(self) -> dict[str, Any]:
        """The shared part of a STATE message (ack_input is added per client)."""
        return {
            "tick": self.tick,
            "phase": self.phase,
            "time_left": round(self.time_left(), 1),
            "overtime": self.overtime,
            "score": dict(self.score),
            "players": [p.to_dict(self.clock) for p in self.players.values()],
            "bullets": [b.to_dict() for b in self.bullets],
            "emps": [e.to_dict() for e in self.emps],
            "walls": [w.to_dict() for w in self.firewalls],
            "turrets": [t.to_dict(self.clock) for t in self.turrets.values()],
            "cores": [c.to_dict(self.clock) for c in self.cores.values()],
        }
