# Cyber Heist — Project Roadmap

Top-down 2D multiplayer LAN action game. Two teams (RED vs BLUE) break into the
enemy vault, download data cores, carry them home, and defend their own vault.
Killing enemies is not enough: the team that **delivers** the most data before
the timer ends wins.

**Stack:** Python 3.10+, `socket` + `threading` (standard library) for ALL networking,
`pygame-ce` for rendering/input/sound only. Server is authoritative.

---

## Architecture (fixed decisions)

| Decision | Choice | Why |
|---|---|---|
| Transport | TCP for everything (game + control); UDP only for LAN discovery (M3) | Reliable, simple on Wi-Fi; TCP_NODELAY keeps latency low |
| Concurrency | Thread per client (reader) + a writer thread draining a bounded per-client queue | A slow client never blocks the game loop or other players |
| Authority | Server simulates everything at 20 Hz; clients send inputs only | Prevents cheating, one source of truth |
| Protocol | 4-byte length prefix + UTF-8 JSON `{type, seq, ts, data}` | Clear framing, human-readable in logs (see PROTOCOL.md) |
| Rendering | pygame-ce, 1280×720 window, camera follows the player over a 2400×1400 world | |
| Config | `--host`, `--port`, `--name` CLI args on both sides; server binds `0.0.0.0` | Real LAN, never hardcoded localhost |

### Planned folder layout
```
cyber_heist/
  common/    config.py, protocol.py, logger.py, map_data.py
  server/    server.py (network), game_state.py (simulation), entities.py
  client/    main.py (pygame loop), network.py, renderer.py, hud.py, assets/
  tools/     bot_swarm.py (headless fake players for load tests)
  tests/     test_protocol.py, test_game_rules.py
```

---

## Milestone 1 — Network backbone + moving players
**Goal:** 3–5 laptops on the same Wi-Fi see each other move in real time.

- `common/protocol.py`: framing, encode/decode, validation, sequence numbers, `ProtocolError`.
- `common/logger.py`: timestamped console logs (`HH:MM:SS.mmm | SERVER | INFO | ...`), optional `--log-file`.
- Server: accept loop, thread per client, handshake `HELLO → WELCOME/REJECT`
  (version check, server full, duplicate names), auto team balancing,
  20 Hz game loop broadcasting `STATE`.
- Heartbeat: client sends `PING` every 1 s, server replies `PONG`; server drops
  clients silent for 8 s, client gives up on a server silent for 8 s.
- Bounded send queues: `STATE` is droppable when a client lags, critical messages are not.
- Client: connect with CLI args, network thread, WASD movement, camera, draw
  players as team-colored circles with names, HUD showing ping + team.
- `tools/bot_swarm.py`: spawn N headless bots to prove 5+ concurrent clients.
- Server prints its LAN IPs at startup so teammates know what to connect to.

**Done when:** server on laptop A, real clients on B and C, plus 5 bots, all moving
smoothly; disconnecting one doesn't affect others; logs show join/leave/timeouts/RTT.

**Covers requirements:** 1 (sockets), 2 (real LAN), 3 (concurrency), 4 (protocol), 6 (logging).

---

## Milestone 2 — The heist (core gameplay)
**Goal:** a complete, winnable match.

- **Map:** tile-based walls (from `map_data.py`), two bases, mid-map cover, server-side collision.
- **Combat:** mouse aim, click to fire. Server spawns bullets, checks hits, enforces
  fire cooldown. HP, death, 3 s respawn at own base, kill feed.
- **Data cores:** each vault holds cores. Stand on the enemy terminal and **hold E for 2 s**
  to download (progress bar; interrupted if you take damage).
  The carrier moves 15% slower and is visible to everyone.
- **Drop and recover:** the carrier dies → the core drops at that spot. Enemies can pick it up;
  the owning team touches it to return it, or it auto-returns after 15 s.
- **Deliver:** carry the core into your own base → +1 score, `EVENT capture`. The captured core
  respawns in its vault after `CORE_RESPAWN_SECONDS` (5 s, tunable in `common/config.py`), so a vault never runs dry.
- **Match flow:** lobby (team pick + READY) → 5-minute match → results screen (MVP, kills, captures).
- **Team chat:** Enter to type, team-only (not a 1-to-1 chat app).
- New messages: `READY`, `TEAM_SELECT`, `MATCH_START`, `MATCH_END`, `INPUT` gains `aim/fire/interact`.

**Done when:** two pairs of players can play a full match on separate laptops and a winner is shown.

---

## Milestone 3 — Reliability, cool features, demo polish
**Goal:** feels like a real game, survives bad Wi-Fi, impresses at the demo.

**Reliability and control (requirement 5, several layered mechanisms):**
- **Reconnect with session token:** `WELCOME` includes a token. If Wi-Fi blips, the client
  auto-retries (backoff 1s/2s/4s) and resumes with the same player, team and score for 30 s.
- Heartbeat timeouts, bounded queues with droppable snapshots (from M1).
- Input rate limiting (flood guard) and server-side validation (speed, fire rate, interact range).
- Protocol version check and frame-size limits.
- **Client interpolation:** render 100 ms in the past between two snapshots, so movement
  stays smooth even with jitter. Optional local prediction for your own player.

**Cool features (pick what time allows, in this order):**
1. **LAN auto-discovery:** server answers UDP broadcast `DISCOVER` on port 5556, and the client
   shows a server browser, so nobody types IPs.
2. **Classes:** Hacker (downloads 2× faster), Enforcer (+50% HP, slow), Ghost (fast, short dash).
3. **Abilities on Q:** EMP grenade (stuns and cancels downloads in a radius), deployable firewall
   wall (10 s), dash.
4. **Base turrets** that shoot intruders slowly. They are hackable to disable for 10 s.
5. **Fog of war:** you only see enemies within vision range of you or a teammate.
6. **Minimap**, kill feed, damage numbers, screen shake, neon glow style, sound effects.
7. **Overtime:** on a tie, next capture wins.
8. **Server admin console:** `/players`, `/kick <name>`, `/start`, `/end`, `/stats`.
9. **Network HUD (F3):** ping, packets/s, dropped snapshots, reconnects (great for the viva).

**Done when:** pulling a client's Wi-Fi for 5 s and re-enabling it resumes the same player;
the 10-bot stress test runs at 20 Hz; the demo script below works end to end.

---

## Requirement checklist

| # | Requirement | Where |
|---|---|---|
| 1 | Real sockets, no frameworks | `socket`, `threading` only; pygame never touches the network |
| 2 | Real network | `--host/--port` args, bind `0.0.0.0`, tested on 3+ laptops |
| 3 | 3–5+ concurrent clients | thread per client + writer queues; bot swarm test |
| 4 | Application protocol | PROTOCOL.md, length-prefixed JSON, typed messages |
| 5 | Reliability/control | heartbeat + timeout, reconnect tokens, droppable queues, rate limiting, validation, interpolation |
| 6 | Timestamped logs | `common/logger.py` on server, clients and bots |

## Pair work split
- **Partner A — server and networking:** protocol, server threads, game rules, reconnect, discovery, admin console.
- **Partner B — client and gameplay feel:** pygame loop, rendering, HUD, input, interpolation, sounds, map design.
- Both: protocol changes go into PROTOCOL.md first, then code. Short branches and frequent merges.

## Demo script (5 minutes)
Rehearsed end to end on one PC with bots (see "one-PC rehearsal" below); on demo day laptops B-D
replace the bot laptops.
1. **Server (laptop A):** `python -m server.server --port 5555 --match-seconds 180`. Show the printed
   LAN IPs and the timestamped log. Type `help` in the server terminal to show the admin console.
2. **Join:** laptops B, C, D run `python -m client.main --name <name>` and pick the server in the LAN
   browser (no IP typed). Everyone starts **unassigned**: press **1** (RED) or **2** (BLUE), a class
   with **3/4/5**, then **R** for READY (READY is refused until a team is picked).
3. **Load:** `python -m tools.bot_swarm --host <A's IP> --count 5` (bots pick the smaller team and READY
   themselves). In the server terminal run `list` (everyone, team, class, ping), then
   `say Welcome to Cyber Heist` (shows in every chat). The match starts when everyone is READY
   (or force it with `start`). Show `stats`: 8+ clients at 20 Hz.
4. **Play (3 min):** show fog of war (enemies appear only in sight; the minimap respects it), Tab for the
   scoreboard, Q abilities (EMP, firewall, dash). Hack the enemy turret (hold E 2 s → off 10 s),
   download a core (hold E), get killed (damage numbers, screen shake, the core drops), a teammate
   picks it up and captures. M mutes the sound.
5. **Reliability:** turn Wi-Fi off on one laptop for 5 s (or press F9). The server log shows the
   timeout/hold, the client shows "Reconnecting..." and resumes the same player (same score on Tab).
   Press **F3** for the network HUD: ping, packets/s, dropped snapshots, 0 prediction fixes.
6. **Admin and end:** `kick <bot name> demo over` (its token stops working), then `end`. Everyone sees
   the results screen ("ended by the server admin"); on a tie, overtime would have run instead.

**One-PC rehearsal** (run from the project root, `<IP>` = this PC's LAN IP):
```bash
python -m server.server --port 5555 --match-seconds 120                    # terminal 1 (admin console)
python -m tools.bot_swarm --host <IP> --count 4 --role mixed                # terminal 2
python -m tools.bot_swarm --host <IP> --count 2 --role runner --prefix Run  # terminal 3: hack, download, capture
python -m tools.bot_swarm --host <IP> --count 1 --prefix Drop --drop-one-after 15 --drop-mode reconnect
python -m client.main --host <IP> --name Alice                              # 1/2, 3/4/5, R
```
Mixed bots shoot the runners a lot, so a capture can take a while; to show hack -> download -> capture
quickly, run only `--count 3 --role runner` (captures within ~25 s of the start).
Rehearsed on 2026-12-13: all steps passed (help/list/say/stats/kick/end, drop + resume, turret hack,
0 prediction fixes, 20.0 Hz); a runner-only run showed hack, pickup, capture and turret back online.
