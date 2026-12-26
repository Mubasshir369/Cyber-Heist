# CLAUDE.md — Cyber Heist

University networking lab project (pair work): a top-down multiplayer LAN action game
in Python. Read `PLAN.md` (roadmap and milestones) and `PROTOCOL.md` (wire protocol)
before making changes.

## Hard rules (graded requirements — never break these)
1. Networking uses ONLY the standard library: `socket`, `threading`, `selectors`, `queue`, `struct`, `json`.
   No networking libraries (no websockets, twisted, asyncio wrappers from PyPI, ZeroMQ, Flask, and so on).
   `pygame-ce` is for rendering, input and sound only and must never touch the network.
2. Never hardcode `127.0.0.1`/`localhost`. Host and port always come from CLI args
   (`--host`, `--port`). The server binds `0.0.0.0` by default.
3. The server must handle 5+ clients concurrently. No blocking call on one client may
   stall the game loop or other clients (use per-client reader threads + bounded writer queues).
4. All messages follow PROTOCOL.md. Update PROTOCOL.md **first** when adding or changing a message.
5. Keep reliability mechanisms working: heartbeat/timeout, droppable STATE queue,
   input rate limit, server-side validation, reconnect tokens (M3).
6. Every network event is logged with a timestamp through `common/logger.py` on both
   server and client: connect, handshake, join/leave, timeouts, errors, reconnects,
   chat, game events, and periodic STATS (clients, inputs/s, dropped snapshots, RTT).

## Architecture
- The server is authoritative. It simulates at 20 Hz in `server/game_state.py`. Clients send inputs only.
- Shared constants live in `common/config.py`. No magic numbers elsewhere.
- Keep networking code (`server/server.py`, `client/network.py`) separate from game logic and rendering.
- The client renders interpolated snapshots (about 100 ms behind) once M3 starts.

## Commands
```bash
python -m server.server --host 0.0.0.0 --port 5555
python -m client.main --host <SERVER_LAN_IP> --port 5555 --name Alice
python -m tools.bot_swarm --host <SERVER_LAN_IP> --port 5555 --count 5 [--role mixed|raider|fighter|runner]
python -m tools.run_m2 --host <THIS_LAPTOP_IP> --clients 2 --bots 2 --server-arg=--match-seconds=60
python -m pytest -q
```
Run everything from the project root (packages use `python -m`).

## Working style
- Work milestone by milestone as in PLAN.md. Finish and test one before starting the next.
- After each feature: run the server + 2 clients + bot swarm locally, and check the logs for errors.
- Write unit tests for the protocol (framing, partial reads, bad frames) and game rules (pickup/drop/capture).
- Type hints, small functions, docstrings on public classes. Python 3.10+.
- Keep code readable for a viva: both students must be able to explain every networking line.
- Don't add dependencies beyond `requirements.txt` without asking.

## Current milestone
M4 — Maps and humanoid players: complete, merged to main and tagged `m4` (protocol v13); `m3` stays as the fallback.
Four mirrored maps (heist_v1, server_farm, rooftops, vault_ring), lobby map vote (MAP_VOTE, majority; server map
on no votes or a tie with it), `--map` and admin `map`, MATCH_START carries the map; top-down humanoid players
(client drawing only); predictor replays inputs sent before the first STATE. 272 unit tests; live bot runs on
every new map at 20.0 Hz with 0 prediction fixes. Screenshots in docs/screenshots/.
Next: re-run the 4-laptop checklist in TESTING.md (incl. the per-map check); viva notes in VIVA.md.
