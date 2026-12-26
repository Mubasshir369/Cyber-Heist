# Cyber Heist: viva cheat sheet

**One line:** a top-down 2-team LAN heist shooter. The server is authoritative at 20 Hz over raw TCP
(standard library only), and the pygame clients send only inputs and draw what the server says.

## Architecture
| Where | Threads | Job |
|---|---|---|
| Server main | 1 | `accept()` loop on `0.0.0.0:<port>` (0.5 s timeout so Ctrl+C works) |
| Per client (server) | reader + writer | reader: blocking `recv`, unframe, validate, hand to game. Writer: drains a **bounded queue (64)** |
| Game loop (server) | 1 | 20 Hz tick, see below. The only thread that changes game state (under one lock) |
| Extras (server) | discovery (UDP 5556), admin console (stdin) | both put work in queues; commands run between ticks |
| Client | pygame main + net reader + net writer (+ reconnect) | pygame never touches a socket; `network.py` hands messages over through queues |

**Tick loop (every 50 ms):** run the admin commands → `game.step` (one queued INPUT per player,
movement, bullets, turrets, cores, timers) → snapshot → **fog view per team** → events → STATE to
each client (droppable) → SCOREBOARD 1 Hz → heartbeat timeouts → STATS every 5 s. Sleep until the next tick.

**Why it can't stall:** a slow client only fills **its own** writer queue. STATE is skipped for it
when 8+ messages are waiting, and a completely full queue disconnects it. No `send` ever runs on the
game thread. Result: 5+ (tested 7–10) clients with no effect on the tick.

## Protocol in brief (PROTOCOL.md, version 13)
- **Framing:** `[4-byte big-endian length][UTF-8 JSON]`, max 64 KB. TCP is a byte stream, so
  `recv_exact` loops until the whole frame is read (partial reads are unit-tested).
- **Envelope:** `{type, seq, ts, data}`. The type comes from a whitelist and `seq` must strictly
  increase. Any violation → `ERROR {code}` + close.
- **Handshake:** `HELLO {name, version, token?}` → `WELCOME {player_id, team, token, map, tick_rate, phase}`
  or `REJECT {code}`. The client must send HELLO within 5 s.
- **Client → server:** HELLO, INPUT (20/s: seq_in, dx, dy, aim, fire, interact, ability), PING (1/s),
  CHAT, READY, TEAM_SELECT, MAP_VOTE (v13, lobby only), BYE.
- **Server → client:** WELCOME/REJECT/ERROR, STATE (20 Hz, droppable), EVENT, SCOREBOARD (1 Hz,
  droppable), LOBBY (v13: `map`, `maps`, `votes`), MATCH_START/END (MATCH_START names the `map`), PONG, CHAT, BYE.
- **Critical vs droppable:** STATE and SCOREBOARD can be skipped because the next one replaces them.
  Events, chat and match messages are never dropped.

## Reliability, layer by layer
1. **Heartbeat:** PING every 1 s. A peer that is silent for 8 s is dropped, on both sides. PONG carries RTT and drop counters.
2. **Reconnect tokens:** the 32-hex token in WELCOME is also saved to `~/.cyber_heist/`.
   - On a drop without BYE, the server **holds the slot for 30 s**.
   - The client retries after 1, 2, 4, 4... s with `HELLO {token, reconnect: true}` and gets the **same
     player_id, team and stats** back.
   - If the old socket is still live, the server answers `session_active` and the client retries.
   - BYE, a kick or a flood removes the player at once, and the token stops working.
3. **Rate limits:** at most 100 messages/s in total (over that for 3 s without a pause = flood →
   ERROR + removal), INPUT at most 60/s (we send 20), and CHAT at most 5 per 5 s.
4. **Validation:** clients send only a direction and buttons, never positions.
   - dx/dy are clamped to [-1, 1], and NaN or wrong types are ignored.
   - Stale `seq_in` is ignored.
   - Speed (260 px/s), fire rate (0.25 s) and interact range (60 px) are the server's own numbers.
   - Bad input is counted (`clamped / stale / invalid`) but never kills the connection.
5. **Input queue:** a FIFO of up to 4 INPUTs per player, with **exactly one applied per tick**.
   - Jitter (2 INPUTs in one tick) doesn't lose a step.
   - On overflow the oldest is dropped, so latency can't build up.
   - On an empty tick, motion is frozen. `STATE.ack_input` = the last INPUT *applied*.
6. **Prediction + reconciliation:** my client moves my player immediately with the **same** function
   the server uses (`common/physics.step_motion`).
   - On each STATE it rewinds to the server position, then replays the INPUTs the server hasn't acked yet.
   - A mismatch counts as a "fix" (F3). We measure **0 fixes** in live runs.
   - **Bug we found (M4):** an INPUT sent after MATCH_START but *before* the first STATE was applied by
     the server but never predicted (no position yet, so the client dropped it) → 1 fix of 13 px (one
     step). Slower map loading made the window wider. Fix: the predictor still *remembers* the input and
     replays it at the first STATE. Regression test `test_input_sent_before_the_first_state_is_replayed_not_lost`
     fails on the old code and passes on the new one.
7. **Interpolation:** other players are drawn 100 ms in the past, blended between two snapshots, so 1–2
   lost or late STATEs are invisible.
8. **Fog of war on the server:** enemies outside vision (500 px, line of sight through walls and
   firewalls) are **never sent**, so a modified client has nothing to reveal.

## Maps and map vote (M4, protocol v13)
- **4 maps:** Heist, Server Farm (tight aisles), Rooftops (open, long sightlines), Vault Ring (central
  plaza; 2-tile side doors are the chokepoint). Tiles are **never sent**: both sides build the map from
  `common/map_data.py`, the wire only carries the map id.
- **Fair by construction:** only the left half is written; the right half is its mirror with RED/BLUE
  swapped (turret pads `q`/`p` are mirror letters too). Tests check every map: mirror-symmetric, closed
  border, bases/terminals/turrets reachable (BFS over tiles), no spawn box inside a wall.
- **Vote:** `MAP_VOTE {map}` in the lobby, validated on the server (string, known id, lobby phase; else a
  notice). Pick = most votes from **connected** players; no votes or a tie with the server map → the
  server map (`--map`, admin `map <id>`, which also clears votes); other ties → first in list order.
- **Same map everywhere:** MATCH_START carries the map id; every client (and bot) loads it before the
  first STATE, so collision and prediction use the same tiles.

## Key numbers (config.py + our live runs)
| | |
|---|---|
| Tick rate | 20 Hz server and INPUT, 60 FPS client, interpolation delay 100 ms |
| 7 clients (demo rehearsal) | 20.0 Hz, tick work avg 1.6 ms / max 3.2 ms (budget 50 ms), RTT ~1 ms, 117 inputs/s, 0 dropped |
| 10 clients (8 bots + 2 game clients, fog) | 20.0 Hz, tick avg 2.4 ms, 0 dropped snapshots, **0 prediction fixes** |
| Fog of war | per-team view in ≤ 0.26 ms. Inbound traffic per client: 66 → 44 KB/s |
| Reconnect | dropped bot resumed the same player after 7.1 s (window 30 s) |
| New maps (6–8 bots + 1 traced client each) | Rooftops, Server Farm, Vault Ring: 20.0 Hz, **0 prediction fixes**, 0 dropped |
| Humanoid drawing | 12 walking, turning players ≈ 2 ms/frame (60 FPS budget 16.7 ms) |
| Queues | send queue 64, STATE skipped when 8+ messages wait, INPUT queue 4 |
| Tests | 272 unit tests (framing, partial reads, bad frames, rules, fog, turrets, reconnect, admin, maps, vote…) |

## Likely questions
- **Why TCP, not UDP?** Ordered, reliable delivery for events and the handshake, and it's simple to explain.
  We handle TCP's weak spot (a slow receiver blocking the sender) with per-client writer threads and
  droppable snapshots.
- **Why threads, not `selectors`?** One blocking reader per client is easy to reason about. With a
  dozen clients, the thread cost is tiny.
- **What if a client lies?** It can only send a direction and buttons. Everything else is computed
  and checked on the server.
- **Where is the logging?** `common/logger.py`, timestamped on both sides: connect, handshake,
  join/leave, timeouts, reconnects, kicks, chat, game events, and STATS every 5 s.
