# Cyber Heist Protocol v13

v2 (M2) added the tile map, combat, data cores, lobby/match flow and team chat.
v3 (M3) adds reconnect with the session token, REJECT/ERROR codes, and the `connected` flag.
v4 (M3) adds classes (TEAM_SELECT `class`, INPUT `ability`, new STATE player fields) and UDP discovery.
v5 (M3) adds the Hacker EMP and Enforcer firewall (INPUT `aim_dist`, STATE `emps`/`walls`, player `stun`).
v6 (M3) queues INPUTs on the server (exactly one applied per tick; `ack_input` = the last applied one)
and adds PONG `dropped_inputs`.
v7 (M3) adds overtime on a tie (STATE and MATCH_START `overtime`, EVENT `overtime`, MATCH_END `reason`).
v8 (M3) lets players be unassigned: `team: null` in WELCOME, LOBBY and join/leave EVENTs until they pick one.
v9 (M3) adds the server admin console: ERROR `kicked`, server CHAT (`team: null`), MATCH_END reason `admin`.
v10 (M3) adds SCOREBOARD (1 Hz, for the Tab scoreboard).
v11 (M3) adds fog of war: STATE is filtered per team on the server (see "Fog of war").
v12 (M3) adds base turrets (STATE `turrets`, player `hack`, bullet `kind`, EVENT `turret_hacked`/`turret_online`,
kill `turret`).
v13 (M4) adds more maps and a lobby map vote (MAP_VOTE, LOBBY `map`/`maps`/`votes`/player `vote`); MATCH_START
`map` names the map of that match and every client loads it.
An older client is rejected with REJECT `{code: "version"}`.

## Framing (TCP)
```
[4 bytes: payload length, big-endian unsigned int][payload: UTF-8 JSON]
```
Maximum payload size is 64 KB. Larger or zero lengths, invalid JSON, or missing fields
cause a `ProtocolError`. The server then sends `ERROR {code, reason}` (best effort) and closes
the connection. Codes: `frame_too_large`, `bad_frame` (zero length), `bad_json`,
`bad_envelope` (missing/wrong fields, unknown type), `bad_seq` (seq not increasing).

## Envelope
```json
{"type": "INPUT", "seq": 42, "ts": 1765526400.123, "data": { ... }}
```
- `seq`: per-connection counter that increases strictly. The receiver rejects repeats.
- `ts`: sender wall-clock time (used for logs and RTT).

## Handshake
```
client → HELLO   {name, version, token?, reconnect?}
server → WELCOME {player_id, name, team, token, resumed, resume_window, world, map, tick_rate, phase}
       | REJECT  {code, reason}  (version mismatch, server full, bad name, ...)
       | ERROR   {code: "token_expired", reason}   (token unknown or its slot expired)
       | ERROR   {code: "session_active", reason}  (reconnect: true, but the old connection is still live)
```
After 5 s with no HELLO, the server closes the socket. There is one handshake path: the
version check comes first, then the token (resume) or the name (new player).
- `world` = `{width, height}` in pixels; `map` = name of the map currently loaded on the server (the map
  of the running or last match; the lobby's next pick is in LOBBY `map`, see "Maps and map vote"); the tiles are NOT sent: both sides build the map from `common/map_data.py` (client refuses an unknown map); `token` is issued from M1 but only used for reconnect in M3.
- `phase` is `"LOBBY"`, `"MATCH"` or `"RESULTS"`. A player joining mid-match also gets a MATCH_START.
- REJECT codes: `version`, `full` (held slots count), `bad_name` (1-16 chars of `A-Z a-z 0-9 _ -`),
  `name_taken`, `first_message` (first message not HELLO), `shutting_down`.

### Reconnect (v3)
- WELCOME's `token` is a random 32-hex-digit session token. The client keeps it (in memory, and the
  pygame client also in `~/.cyber_heist/session_<name>.json`, so a restarted client can resume).
- If a joined client's connection ends **without** BYE (socket error, 8 s heartbeat timeout), the server
  **holds the slot for 30 s** (`resume_window`): the player leaves the world (`connected: false`), keeps
  name, team and stats, drops a carried core, cancels a download, and loses READY. EVENT `disconnect`.
- `HELLO {name, version, token}` within the window resumes the **same player_id**: WELCOME with
  `resumed: true` (the `name` field is ignored), EVENT `reconnect`, and a catch-up message for the
  current phase (LOBBY, MATCH_START, or the last MATCH_END). In a match the player respawns in their base.
- A live slot is **never taken over**. If the token's player is still connected:
  - HELLO without `reconnect` (a new client process, e.g. a second window with the same `--name` and
    session file): it joins as a **new player** with a fresh token. If the name is in use it gets a
    numbered one (`Alice` → `Alice2`); WELCOME `name` is the name actually given.
  - HELLO with `reconnect: true` (sent only by the client's own retry loop after a drop):
    `ERROR {code: "session_active"}` and close. The server has not noticed the old connection die yet
    (up to the 8 s heartbeat timeout); the client keeps retrying with backoff and resumes once the slot is held.
- Unknown or expired token → `ERROR {code: "token_expired"}` and close. The client then joins with a
  fresh HELLO without a token (a new player).
- After 30 s away: EVENT `leave` (reason "did not reconnect within 30 s") and the token is forgotten.
- BYE, a kick, a flood disconnect, or a server shutdown removes the player at once (no slot held).
- Client retry schedule after a drop: wait 1 s, 2 s, 4 s, then every 4 s, until 30 s have passed.
  INPUT is not sent while reconnecting. A BYE or ERROR from the server is final (no retry).

## Client → Server
| type | data | notes |
|---|---|---|
| HELLO | name, version, token? | first message only |
| INPUT | seq_in, dx, dy, aim_angle, fire, interact, ability, aim_dist | sent 20/s (one per server tick); queued, one applied per tick; rate-limited at 60/s |
| PING | t, rtt_ms? | every 1 s (heartbeat); `rtt_ms` = client's last measured RTT (or null), reported for server STATS |
| CHAT | text (1-120 chars after trimming) | team-only; max 5 per 5 s per player (flood guard) |
| READY | ready: bool | lobby only |
| TEAM_SELECT | team: "RED"/"BLUE" or null, class: "hacker"/"enforcer"/"ghost" or null | lobby only; null = keep the current one; see "Classes" |
| MAP_VOTE | map: map id (e.g. "rooftops") or null | lobby only; null withdraws the vote; see "Maps and map vote" (v13) |
| BYE | reason | graceful leave |

## Server → Client
| type | data | notes |
|---|---|---|
| WELCOME / REJECT | see above | |
| ERROR | code, reason | sent just before the server closes the connection (protocol error, expired token, flood, `kicked` by the admin) |
| STATE | tick, time_left, score, players[], bullets[], cores[], ack_input | 20 Hz, **droppable** if the client lags |
| EVENT | kind + fields | see "EVENT kinds" below |
| SCOREBOARD | players[] | 1 Hz while a match runs, **droppable** like STATE; see "Message details" |
| LOBBY | players[], countdown, min_players | sent on every lobby change and once a second during the countdown |
| MATCH_START / MATCH_END | config / results, mvp | critical |
| PONG | t (echo of PING.t), dropped_snapshots, dropped_inputs | RTT = now − t; `dropped_snapshots` = STATEs skipped for this client so far; `dropped_inputs` = this client's INPUTs dropped from a full input queue so far |
| CHAT | team, sender, sender_id, text | delivered only to players on `team` (the sender's), including the sender; `team: null, sender: "SERVER", sender_id: null` = admin broadcast to everyone |
| BYE | reason | server shutdown or kick |

## Client-side smoothing (no protocol change)
- Interpolation: other players, bullets and cores are drawn 100 ms behind the newest STATE, blended
  between the two snapshots around that moment. Server time = `tick` x 50 ms.
- Prediction: the local player moves at once on each INPUT, using the server's own movement code
  (`common/physics.step_motion`, one tick per INPUT). On each STATE the client snaps to its
  `players[me].x/y`, drops inputs with `seq_in <= ack_input`, and replays the rest, one tick per input.
  This matches the server's input queue (below): the server also moves exactly one tick per INPUT and
  freezes the motion on a tick without one. The server stays authoritative; corrections are only
  smoothed on screen.

## UDP discovery (M3, port 5556)
Lets a client find servers on the LAN without typing an IP. One JSON object per UDP datagram
(UTF-8, no length prefix: a datagram already has boundaries), at most 512 bytes.
```
client → broadcast :5556   DISCOVER {type, version, nonce}
server → unicast to sender OFFER    {type, version, nonce, name, tcp_port, players, max_players, phase, map}
```
- The client sends DISCOVER to 255.255.255.255 and to the directed broadcast of each of its LAN
  addresses (x.y.z.255, assuming the usual /24 home network), then collects OFFERs for 1 s.
- `nonce`: 16 hex digits chosen by the client; an OFFER with another nonce is ignored (stale or not ours).
- The server's IP is the OFFER's **source address**; `tcp_port` is where to connect over TCP.
- `version` is the server's protocol version; the browser greys out servers with another version.
- `name`: server name (`--name`, default the computer's name), max 32 characters. `phase`: LOBBY/MATCH/RESULTS.
  `map`: the map currently loaded (v13).
  `players` counts held reconnect slots too.
- The server ignores datagrams that are too big, not JSON, not a DISCOVER, or have no valid nonce,
  and answers each source IP at most 10 times per second (one search sends about 3). Every DISCOVER is logged (repeats summed up).
  An OFFER is small, so the reply can't be used to amplify traffic.
- Discovery is optional: if UDP is blocked (firewall, campus Wi-Fi), type the IP in the browser (M)
  or pass `--host`.

## Heartbeat and flow control
- Client sends `PING` every 1 s. Server drops a client silent for 8 s; client gives up on a server silent for 8 s.
- Each client has a bounded send queue on the server (64). `STATE` is skipped when 8+ messages are already
  waiting (counted as a dropped snapshot); if the queue is completely full the client is disconnected,
  because critical messages are never dropped.
- Rate limits (server, per client, sliding 1 s windows; excess is discarded and logged, summed up every 2 s):
  - all messages: 100/s. Over that limit **without a 1 s pause for 3 s** = flood → `ERROR {code: "flood"}`,
    then the player is removed at once (no reconnect slot). The ERROR is best effort: TCP may reset a
    connection that is still flooding before the client reads it.
  - `INPUT`: 60/s (the client sends 20/s).
  - `CHAT`: 5 per 5 s (EVENT notice to the sender).
- INPUT validation: `seq_in` must be an int and newer than the last applied one (else ignored as
  stale); `dx`, `dy`, `aim_angle` must be finite numbers and `fire`, `interact` booleans (else ignored as
  invalid). `dx`/`dy` outside [-1, 1] are clamped and the diagonal normalised (counted as suspicious).
  The client sends only a direction and buttons, so speed (260 px/s), fire rate (one shot per 0.25 s) and
  interact range (60 px from the terminal) are always the server's own numbers. STATS counts
  `rate_limited`, `clamped`, `stale` and `invalid` inputs; no bad input ever closes the connection.
- Input queue (v6): during a match, a valid INPUT is not applied at once but put in the player's FIFO
  queue (max 4); outside a match valid INPUTs are acknowledged as received and otherwise ignored.
  Each MATCH tick the server takes **exactly one** INPUT from the queue and applies it; `STATE.ack_input`
  is the `seq_in` of the last INPUT applied (not just received). So two INPUTs that arrive inside one
  tick (network jitter) are both applied, over two ticks, just as the client predicted them.
  - Queue full: the **oldest** waiting INPUT is dropped, so a burst can't build up latency. Drops are
    counted in STATS (`input_drops`) and sent to the client in PONG `dropped_inputs` (F3 panel).
  - Queue empty on a tick: no movement. The predicted motion state (position, dash, ability cooldown,
    stun) is frozen for that tick, because the client predicts it once per INPUT; no new Q is used.
    Held actions keep their last state: `fire`, `interact` (E) and the aim.
  - The queue is cleared when the phase changes and when a player reconnects.
- A protocol error (bad frame, JSON, envelope or seq) gets `ERROR {code}` and the player is removed at
  once (a broken client is not a network drop).
- All message types above are implemented, except UDP discovery (M3 Phase B).
- CHAT: control characters are removed and spaces trimmed; empty or >120-char messages are dropped with an
  EVENT notice, and so is anything over 5 messages per 5 s from one player.

## Message details
Coordinates are world pixels (origin top-left, y down). Angles are radians, 0 = right, +pi/2 = down.

### INPUT (client -> server)
| field | type | meaning |
|---|---|---|
| seq_in | int | client's input counter, echoed back as STATE.ack_input |
| dx, dy | float in [-1, 1] | movement direction (server normalises diagonals) |
| aim_angle | float | where the mouse points, relative to the player |
| fire | bool | left mouse button held; server fires at most every 0.25 s |
| interact | bool | E held |
| ability | bool | Q held: the class ability (dash / EMP / firewall); optional, default false |
| aim_dist | float >= 0 | distance from the player to the mouse in px (where an EMP lands); optional, default 400 |

All fields except `ability` and `aim_dist` are required; an INPUT with a missing or wrongly typed field
(including a non-bool `ability` or a non-finite `aim_dist`) is ignored (counted as `invalid` in STATS). Valid
inputs go into the input queue (see "Heartbeat and flow control"). Inputs from a dead player are taken
from the queue (and acknowledged) but have no effect.

### STATE (server -> client)
`{tick, phase, time_left, overtime, score: {RED, BLUE}, players: [...], bullets: [...], cores: [...], emps: [...], walls: [...], turrets: [...], ack_input}`

Sent only while `phase` is MATCH. `time_left` is seconds until the match ends; in overtime
(`overtime: true`) it is the seconds left of the overtime cap.

- `score`: captures per team.
- `players[]`: `{id, name, team, class, x, y, aim, hp, max_hp, alive, respawn_in, protected, carrying, download,
  connected, dash, ability_cd, stun, hack}`; `hack` = progress 0..1 while hacking the enemy turret, else null; `class` and `max_hp` see "Classes"; `dash` = ticks of dash left (0 = not dashing);
  `ability_cd` = ticks until Q works again (0 = ready); `stun` = ticks of EMP stun left (0 = free).
  All three are whole ticks so client prediction can replay exactly;
  `connected` is false while the player's slot is held after a drop (clients don't draw them);
  `respawn_in` is seconds until respawn (null while alive); `protected` is true during spawn protection;
  `carrying` is the carried core id or null; `download` is progress 0..1 while holding E on the enemy terminal, else null.
- `bullets[]`: `{id, x, y, team, kind}`; `kind` is `gun` (a player's shot) or `turret` (slow, dodgeable).
- `emps[]`: `{id, x, y, team}` - EMP grenades in flight.
- With fog of war, `players`, `bullets` and `emps` only hold what the receiving team may see (below).
- `turrets[]`: `{team, x, y, aim, disabled_for}` - one per base; `disabled_for` = seconds until it works
  again after a hack (0 = active). Not fog-filtered (they never move).
- `walls[]`: `{id, team, tiles: [[col, row], ...], until_tick}` - firewalls. A wall blocks players (of both
  teams) and bullets on every tick `t < until_tick`; it was placed at the end of an earlier tick and
  blocks from the next one. Prediction uses `until_tick` to know which walls exist on each replayed tick.
- `cores[]`: `{id, team, state, x, y, carrier, return_in}`; `team` owns the core (it sits in that team's vault);
  `state` is `"vault"`, `"carried"`, `"dropped"` or `"captured"`; `carrier` is a player id or null;
  `return_in` is seconds until a dropped core auto-returns (null otherwise).

### Fog of war (v11, server-side)
Each STATE is filtered for the receiving player's team **on the server**, so a modified client has
nothing hidden to reveal. The team's *viewers* are its alive, connected players.
- `players[]`: all of my own team; an enemy only if some viewer is within `VISION_RANGE` (500 px)
  **and** has line of sight to them (the straight line is not blocked by a wall or an active
  firewall, sampled every `FOG_LOS_STEP` px). A **core carrier is always sent** to everyone.
  Away (held) enemies are never sent.
- `bullets[]`, `emps[]`: my team's always; an enemy's only within `VISION_RANGE` of a viewer (no line
  of sight needed, so you can always see a shot that can hit you).
- Not filtered: `walls` (firewalls are structures, and client prediction collides with them),
  `cores`, the score and timer, EVENTs (they carry names, not live positions) and SCOREBOARD.
- Clients draw a dark shade outside the vision circles of their team.

### SCOREBOARD (server -> client)
`{players: [{id, name, team, class, kills, deaths, captures, returns, ping, connected}]}` - every player
in the match (held slots included, `connected: false`), sent to everyone once per second while the
phase is MATCH (`SCOREBOARD_INTERVAL`). `ping` is the RTT in ms the server last measured for that
client (null if unknown). It is separate from STATE because STATE only lists the players a client may
see (fog of war) and these numbers change rarely, so 1 Hz is enough (about 1 KB/s instead of adding
them to every 20 Hz STATE). Droppable: the next one follows in a second. Clients show it while Tab is
held.

### EVENT kinds
| kind | fields |
|---|---|
| join | player_id, name, team |
| leave | player_id, name, team, reason |
| disconnect | player_id, name, team, hold_seconds (connection lost; slot held this long) |
| reconnect | player_id, name, team, away_seconds (same player back with its token) |
| kill | killer_id, killer, victim_id, victim, team (killer's team; killer fields null if the killer left or a turret killed), turret (the turret's team when a turret killed, else null) |
| download_start | player_id, name, core_id (the vault core that would be taken; the real one is in `pickup`) |
| download_cancel | player_id, name, reason: `released` (let go of E), `moved` (left the terminal), `damage`, `unavailable` (vault emptied), `disconnected`, `emp` |
| emp | id, x, y, radius, team, by_id, by, stunned: [names] (an EMP burst; clients draw a ring) |
| firewall | id, team, by_id, by, tiles, seconds (an Enforcer placed a wall) |
| pickup | player_id, name, core_id, core_team |
| drop | player_id, name, core_id, x, y (carrier died, left or disconnected; the core lies at x, y) |
| return | core_id, core_team, by (defender's name who touched it, or null when it auto-returned after 15 s) |
| capture | player_id, name, team, core_id, core_team, score (new `{RED, BLUE}` totals) |
| core_respawn | core_id, core_team (a captured core is back in its vault, 5 s after the capture) |
| turret_hacked | team (whose turret), by_id, by, seconds (disabled this long) |
| turret_online | team (the turret works again) |
| overtime | seconds, score (the timer ran out on a tie: the next capture wins, at most `seconds` more) |
| notice | text (sent to one player only, e.g. "RED is full - teams must stay balanced") |

### Match flow
```
LOBBY --(>= min_players connected, both teams non-empty, all connected READY: 5 s countdown)--> MATCH
MATCH --(time_left reaches 0, scores differ)--> RESULTS --(10 s)--> LOBBY (READY flags cleared)
MATCH --(time_left reaches 0, scores tied)--> OVERTIME (still phase MATCH, `overtime: true`, 120 s cap)
OVERTIME --(any capture: that team wins)--> RESULTS
OVERTIME --(cap reached, no capture)--> RESULTS (DRAW)
MATCH --(every player left)--> LOBBY
```
The countdown is cancelled if anyone un-readies, joins, leaves or switches team.
Teams (v8): a player who joins in the LOBBY or RESULTS phase is **unassigned** (`team: null`, shown as
"unassigned" in the lobby) until they send TEAM_SELECT with a team. READY is refused with an EVENT
notice while unassigned, and team CHAT is refused (notice) too. A player who joins while a MATCH is
running needs a team at once: they go to the smaller team (a tie is broken at random, never always
RED). If an unassigned player is still around when a match starts (a held slot), the same rule
assigns them. Teams are kept across matches.
A TEAM_SELECT is refused (EVENT notice) outside the lobby, or if the chosen team would have
2+ more players than the other. An unknown class, a non-string team/class, or both null is ignored
and logged (no change).

### Classes
Picked in the lobby with TEAM_SELECT `class` (new players start as `hacker`); kept across matches and
reconnects. All numbers are in `common/config.py` (`CLASSES`, `DASH_*`); the server applies them, the
client only displays them and uses the same speed for prediction.

| class | HP | speed | download | Q ability |
|---|---|---|---|---|
| hacker | 100 | 260 px/s | 1 s (2x faster) | EMP |
| enforcer | 150 (+50%) | 208 px/s (-20%) | 2 s | firewall |
| ghost | 75 | 325 px/s (+25%) | 2 s | dash |

- Carrying a core multiplies speed by 0.85 for every class.
- Dash (ghost): when `ability` is true, the player is moving and `ability_cd` is 0, the next 4 ticks
  (0.2 s) move at 2.5x speed in the input direction, and `ability_cd` becomes 80 ticks (4 s). Holding Q
  dashes again whenever it is ready. A Ghost carrying a core can't dash: Q does nothing and the
  cooldown is not used (`DASH_WHILE_CARRYING = False`).
- EMP (hacker): thrown from the player along `aim_angle`, landing `aim_dist` px away (clamped to 60-400),
  flying 600 px/s; it bursts where it lands, or at the first wall or firewall it meets. Every enemy within
  120 px (alive, connected, not spawn-protected) is stunned for 20 ticks (1 s): no moving, shooting, Q or E,
  and a running download is cancelled (reason `emp`). Cooldown 160 ticks (8 s).
- Firewall (enforcer): a line of 3 tiles, perpendicular to the facing (`aim_angle` rounded to right/down/
  left/up), centred on the tile 90 px in front of the player. Lasts 200 ticks (10 s); cooldown 300 ticks
  (15 s). Refused, with an EVENT notice when Q is first pressed and no cooldown used, if any tile is
  outside the map, a wall, another firewall, or overlaps a living player. Players never respawn inside one.
- Abilities need the player alive, not stunned, with `ability_cd` 0, during a MATCH. Holding Q uses the
  ability again whenever it is ready. EMP throws and wall placements are resolved at the end of the tick
  (after everyone moved), so all players in a tick see the same walls.

| type | data |
|---|---|
| LOBBY | `players: [{id, name, team, class, ready, connected, vote}], countdown: float or null, min_players: int, map: str, maps: [str], votes: {map: int}` (v13: `map` = the map the match will use if it starts now, `maps` = every map id in vote order, `votes` = votes per map from connected players, player `vote` = that player's map or null) |
| MATCH_START | `duration, time_left, overtime, map` (the map of this match: the client loads it from `common/map_data.py` before drawing the first STATE)`, players: [{id, name, team, class}], cores_per_vault` (critical; `overtime` is true only when a reconnecting player catches up during overtime) |
| MATCH_END | `winner: "RED"/"BLUE"/"DRAW", reason, score, mvp: {id, name, team} or null, players: [{id, name, team, kills, deaths, captures, returns}], results_seconds` (critical) |

`reason`: `time` (the timer ran out with different scores), `overtime_capture` (a capture in overtime
decided it), `overtime_draw` (the overtime cap ran out: DRAW), `admin` (ended from the admin console;
the winner is decided by the score at that moment, equal = DRAW).
Overtime: when the timer reaches 0:00 with equal scores (0-0 included) the match goes on for at most
`OVERTIME_SECONDS` (120 s, server `--overtime-seconds` for tests). Everything keeps working as before
(carried cores, downloads, abilities); the first capture ends the match at once and that team wins.
Winner = more captures (equal = DRAW). MVP = most of captures x100 + returns x30 + kills x10;
ties go to fewer deaths; null if nobody scored.

### Maps and map vote (v13)
Maps (`common/map_data.py`): `heist_v1` (Heist), `server_farm` (Server Farm, tight indoor aisles),
`rooftops` (Rooftops, open roofs and long sightlines), `vault_ring` (Vault Ring, a walled ring round a
central plaza; its side doors are the chokepoint). Only the left half of each map is written; the right
half is its mirror image with the teams swapped, so every map is fair by construction. Tiles are never
sent: a map is named by its id and both sides build it from the same file.
- **Server map:** `--map <id>` (default `heist_v1`), or the admin command `map <id>`. The admin command
  also clears every vote, so it acts as the host's pick until players vote again.
- **Vote:** in the LOBBY a player sends `MAP_VOTE {map}`. The server checks that the id is a string in
  `maps` (otherwise EVENT notice to the sender, logged, no change) and that the phase is LOBBY (otherwise
  notice). `map: null` withdraws the vote. A vote does not cancel the countdown.
- **Pick (majority):** the map with the most votes from **connected** players wins. With no votes, or
  a tie that includes the server map, the server map wins; any other tie goes to the first of the tied
  maps in `maps` order. LOBBY `map` always shows the current pick.
- **Match start:** the pick is loaded for the match and named in MATCH_START `map`; then all votes are
  cleared (each lobby round votes again). A player joining or resuming mid-match gets MATCH_START with
  the same `map`, so every client draws, predicts and collides on the same map.

### Base turrets (v12, server-side)
One turret per base, on the map's turret pad (`q` for RED, `p` for BLUE in `common/map_data.py`). A map
without a pad (`heist_v1`) puts it `TURRET_DISTANCE` (150 px) from the team's terminal toward the map
centre. It does not block movement or bullets (prediction is unchanged).
- Target: the nearest **intruder**: an enemy that is alive, connected, not spawn-protected, inside the
  turret's base, within `TURRET_RANGE` (350 px) but outside its blind spot (`TURRET_BLIND_RADIUS`,
  80 px: it can't aim straight down, so a hacker who reached it is safe from it), and in line of sight
  (walls and firewalls block it).
- Fire: one slow shot every `TURRET_FIRE_INTERVAL` (1.2 s) at the target's current position (no lead):
  `TURRET_BULLET_SPEED` 320 px/s, `TURRET_DAMAGE` 20, range `TURRET_BULLET_RANGE` (450 px). A player
  moving sideways (260 px/s) can dodge it. Turret shots stop at walls and firewalls like any bullet.
- Hack: an enemy holds E (INPUT `interact`) within `TURRET_HACK_RADIUS` (60 px) of an active turret for
  `TURRET_HACK_SECONDS` (2 s): the turret is disabled for `TURRET_DISABLE_SECONDS` (10 s), EVENT
  `turret_hacked`; when it works again, EVENT `turret_online`. Letting go of E, leaving the circle,
  taking damage, an EMP stun or dying resets the progress (`hack` back to null). The hack circle does not
  overlap the terminal, so E means "download" at the terminal and "hack" at the turret.

### Core rules (server-side)
```
VAULT   --(enemy holds E on the terminal for 2 s)-->           CARRIED
CARRIED --(carrier dies, leaves or disconnects)-->              DROPPED (at that spot)
CARRIED --(carrier steps into their own base)-->                CAPTURED (+1 score)
DROPPED --(enemy touches it, not already carrying)-->           CARRIED
DROPPED --(owner team touches it, or 15 s pass)-->              VAULT
CAPTURED --(5 s later)-->                                       VAULT
```

## Rules
- Any new message type is added here **before** it is implemented.
- Every message type is logged at least once on send/receive (INPUT/STATE are summarised in STATS, not per message).

## Server admin console (v9)
Typed in the server terminal (not a network message; `--no-console` turns it off). A thread reads
stdin and puts each line in a queue; the game loop runs the queued commands between ticks, so a slow
or half-typed command never stalls the 20 Hz loop. A leading `/` is optional. Every command is logged
(`ADMIN ...`). An unknown command or bad arguments print the usage and change nothing.

| command | effect |
|---|---|
| `help` | list the commands |
| `list` (`players`) | id, name, team, class, ping, score (kills/deaths/captures/returns, MVP points), connected or held |
| `kick <id or name> [reason]` | connected player: `ERROR {code: "kicked", reason}`, then the connection closes. Held slot: removed. Either way the player leaves at once (EVENT `leave`), their session token is **invalidated** (a reconnect gets `token_expired` and joins as a new player), and no slot is held. |
| `start` | force the match to start from the LOBBY or RESULTS (no READY or countdown needed; unassigned players are put on the smaller team). Needs at least one connected player. |
| `end` | force the running match to end: MATCH_END with `reason: "admin"`. |
| `say <text>` | broadcast `CHAT {team: null, sender: "SERVER", sender_id: null, text}` to every player (same cleaning and 120-char limit as player chat). |
| `map [id]` | (v13) without an id: list the maps, the server map and the current votes. With an id: make it the server map and clear all votes (the next match uses it unless players vote again); an unknown id prints the list and changes nothing. During a match it applies to the next one. |
| `stats` | tick rate and tick work (ms avg/max) of the last STATS window, clients online/held, snapshots and inputs dropped (window and total). |
