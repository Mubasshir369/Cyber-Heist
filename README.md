# Cyber Heist

Top-down multiplayer LAN heist shooter (Python, raw TCP sockets, pygame-ce).
See `PLAN.md` for the roadmap and `PROTOCOL.md` for the wire protocol.

## 1. Local setup (each laptop)
Requires Python 3.10 or newer.

```bash
cd cyber_heist
python -m venv .venv
# Windows:      .venv\Scripts\activate
# macOS/Linux:  source .venv/bin/activate
pip install -r requirements.txt
```

## 2. Find the server laptop's IP
- Windows: `ipconfig` → "IPv4 Address" of the Wi-Fi adapter (e.g. 192.168.0.105)
- macOS: `ipconfig getifaddr en0`
- Linux: `hostname -I`

(The server also prints its LAN IPs when it starts.)

## 3. Run
```bash
# server laptop (--name is what the LAN browser shows; default: the computer's name)
python -m server.server --host 0.0.0.0 --port 5555 --name "Lab PC"

# every player laptop: without --host a server browser opens and lists LAN servers (UDP 5556).
# Pick one with Up/Down + Enter, or press M and type the IP if none shows up.
python -m client.main --name YourName

# or connect directly, skipping the browser
python -m client.main --host 192.168.0.105 --port 5555 --name YourName

# which servers answer on this network? (terminal only)
python -m client.discovery

# load test with fake players
python -m tools.bot_swarm --host 192.168.0.105 --port 5555 --count 5
```

## 4. If clients can't connect
- **Firewall:** on Windows, click "Allow access" for Python on *Private* networks when prompted,
  or allow TCP 5555 (and UDP 5556 for discovery) in Windows Defender Firewall.
  On macOS, allow incoming connections for Python.
- Set the Wi-Fi network profile to **Private** on Windows (Public blocks inbound).
- **Campus/university Wi-Fi often blocks device-to-device traffic (client isolation).**
  Use a phone hotspot or a home router instead; all laptops must be on the same network.
- **Browser empty but `--host` works:** UDP broadcast is blocked (firewall rule for UDP 5556, or the
  network drops broadcasts). Use M in the browser or `--host`; discovery is only a convenience.
- Test reachability: `ping <server-ip>`. Check that both IPs share the same subnet (e.g. 192.168.0.x).

## 5. Playing a match (M2)
1. Everyone joins **unassigned**, then picks a team in the lobby with **1** (RED) or **2** (BLUE); READY is
   refused until you have a team. Teams must stay balanced. Someone joining a running match goes to the
   smaller team.
   Pick a class with **3** Hacker (downloads cores in 1 s), **4** Enforcer (150 HP, slower) or
   **5** Ghost (fast, 75 HP). New players are Hackers. Each class has a **Q** ability:
   - Hacker, **EMP grenade** (every 8 s): thrown toward the mouse (60 to 400 px), it bursts on landing or
     on a wall. Enemies within 120 px are stunned for 1 s and any enemy download is cancelled.
   - Enforcer, **firewall** (every 15 s): a 3-tile wall 90 px in front of you, across your aim. It blocks
     movement and bullets for 10 s. It can't be placed inside walls, on players or on another firewall
     (a notice says why, and no cooldown is used).
   - Ghost, **dash** (every 4 s): a short burst in the direction you move. Not while carrying a core.
   The HUD shows "Q ready", the cooldown, or "Q blocked: carrying".
2. Everyone presses **R** (READY). With at least 2 players, both teams used and everyone ready,
   a 5 s countdown starts the 5-minute match.
3. Download a data core: stand on the **enemy** terminal (yellow ring in their base) and **hold E for 2 s**.
   Taking damage interrupts the download. Carry the core into **your own** base to score.
   If the carrier dies, the core drops: enemies can grab it, and the owners return it by touching it.
   Dropped cores go home after 15 s; captured cores reappear in their vault after 5 s.
4. When the timer ends, the results screen shows the winner, MVP, kills and captures. Then it's back to the lobby.
   **Base turrets:** each base has a turret that fires slow shots at intruders (sidestep to dodge; it
   can't aim at anyone right next to it). Stand in the purple circle by the **enemy** turret and hold
   **E for 2 s** to hack it: it is off for 10 s.
   **Fog of war:** you only see enemies within 500 px of you or a teammate, with a clear line of sight
   (walls and firewalls block it). The server leaves hidden enemies out of what it sends. A core
   carrier is always visible to everyone.
   **Overtime:** if the scores are tied at 0:00 (0-0 included), the match goes on and the **next capture wins**
   at once. The clock shows "OVERTIME m:ss". If nobody captures within 2 minutes, it's a draw.

Quick tests:
```bash
# server with a 60 s match instead of 5 minutes
python -m server.server --port 5555 --match-seconds 60

# maps: heist_v1 (default), server_farm, rooftops, vault_ring. In the lobby players vote with V;
# the most votes wins, no votes or a tie with the server map -> the server map.
python -m server.server --port 5555 --map rooftops
python -m tools.bot_swarm --host <SERVER_LAN_IP> --count 4 --vote vault_ring   # bots vote too (or --vote random)

# overtime test: 20 s match, 30 s overtime cap
python -m server.server --port 5555 --match-seconds 20 --overtime-seconds 30

# everything on one laptop: server + 2 bots + 2 game windows (logs in logs/run_m2/)
python -m tools.run_m2 --host <THIS_LAPTOP_IP> --clients 2 --bots 2 --server-arg=--match-seconds=60

# bot roles: mixed (default), raider, fighter, runner (raider that never shoots)
# classes: auto (raider Hacker, fighter Enforcer, runner Ghost) or --class hacker|enforcer|ghost
python -m tools.bot_swarm --host <SERVER_LAN_IP> --port 5555 --count 2 --role runner
```

Players are top-down humanoids: the torso and gun turn with the aim, the legs swing while walking.
The Hacker wears a hood and backpack, the Enforcer armour and a shield, the Ghost a cloak.
On screen: the minimap (top right) shows walls, turrets, cores and the players you can see (fog
applies there too). Hits show damage numbers, your own hits shake the screen a little.

## Controls
| key | action |
|---|---|
| 1 / 2, R | lobby: join RED / BLUE, toggle READY |
| 3 / 4 / 5 | lobby: class Hacker / Enforcer / Ghost |
| V | lobby: vote for the next map (cycles Heist, Server Farm, Rooftops, Vault Ring) |
| Q | class ability: Hacker EMP toward the mouse, Enforcer firewall in front, Ghost dash |
| WASD | move |
| Tab (hold) | scoreboard: name, team, class, kills, deaths, captures, ping |
| mouse, left click | aim, fire |
| hold E | download a core at the enemy terminal |
| Enter | team chat (Enter sends, Esc cancels) |
| Esc | quit (when not typing) |
| M | sound on/off (sounds: `python -m tools.make_sounds` writes assets/sounds/; missing files are just silent) |
| F3 | network panel: ping, packets/s, dropped snapshots and inputs, prediction fixes, reconnects |
| F9 | test: simulate a 5 s network drop (the client reconnects as the same player) |


## 6. Reconnect (M3)
If the connection drops (Wi-Fi blip, cable, sleep), the client shows "Reconnecting..." and retries
after 1 s, 2 s, 4 s, then every 4 s. The server keeps your player (team, score, stats) for **30 s**;
a carried core drops at once. Within 30 s you come back as the same player; after that you join as new.
The reconnect token is saved in `~/.cyber_heist/session_<name>.json`, so even a restarted client
resumes within the 30 s (`--no-session-file` turns that off).

```bash
# test it without touching Wi-Fi: drop 20 s after start, network "down" for 5 s (or press F9)
python -m client.main --host <SERVER_LAN_IP> --name Alice --simulate-drop-after 20 --drop-seconds 5
# a bot that drops and reconnects
python -m tools.bot_swarm --host <SERVER_LAN_IP> --count 4 --drop-one-after 10 --drop-mode reconnect
```

## 7. Server admin console (M3)
Type commands in the server's terminal while it runs (a leading `/` is optional; `--no-console` turns
it off, e.g. when the server runs in the background). Commands run between ticks, so typing never
slows the game; every command is in the log.

| command | what it does |
|---|---|
| `help` | list the commands |
| `list` (or `players`) | id, name, team, class, ping, K/D/C/R and points, connected or held |
| `kick <id or name> [reason]` | the player sees "Kicked by the admin: reason" and leaves; their token stops working |
| `start` / `end` | force a match start (no READY needed) / end the match now (results say "ended by the server admin") |
| `say <text>` | `[SERVER] text` in everyone's chat |
| `map [name]` | list the maps and votes, or set the server map (clears votes; used by the next match) |
| `stats` | tick rate and tick ms, clients, dropped snapshots and inputs |
