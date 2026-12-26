# Testing on the demo laptops

Four laptops: **A** = server (and a player), **B, C, D** = players. Run every command from the
project root with the venv active (README section 1). The checks below take about 15 minutes.

## 1. Before the demo (every laptop)
- [ ] `git pull` / same commit everywhere (tag `m4`; `m3` is the fallback), `pip install -r requirements.txt`.
- [ ] `python -m pytest -q`: everything passes.
- [ ] `python -m tools.make_sounds`, only if `assets/sounds/` is missing (otherwise the game is just silent).
- [ ] All four laptops on the **same Wi-Fi**. Campus Wi-Fi often isolates devices, so use a phone
      hotspot or your own router if `ping` between laptops fails.

## 2. Firewall (laptop A, once)
Windows: set the network profile to **Private** (Settings > Network > Wi-Fi > the network > Private).
Then, in an **admin** PowerShell:
```powershell
netsh advfirewall firewall add rule name="Cyber Heist TCP" dir=in action=allow protocol=TCP localport=5555 profile=private
netsh advfirewall firewall add rule name="Cyber Heist discovery" dir=in action=allow protocol=UDP localport=5556 profile=private
```
(Or click "Allow access" for Python on *Private* networks when Windows asks.) macOS: allow incoming
connections for Python when prompted. Player laptops need no inbound rule (they only connect out),
except UDP replies for the server browser, which Windows allows automatically.

## 3. Start
```bash
# laptop A: prints its LAN IPs; the terminal is also the admin console (type help)
python -m server.server --host 0.0.0.0 --port 5555 --match-seconds 180 --log-file server_demo.log
# optional: start on another map (heist_v1 default, server_farm, rooftops, vault_ring)
python -m server.server --host 0.0.0.0 --port 5555 --map vault_ring --log-file server_demo.log

# laptops B, C, D (and A as a player): the server browser finds A; Enter to join
python -m client.main --name <YourName> --log-file client_<YourName>.log
# if the browser stays empty (broadcast blocked): connect directly
python -m client.main --host <A's IP> --port 5555 --name <YourName>
```
Can't connect? `ping <A's IP>` from B, check both IPs share the subnet (e.g. 192.168.0.x), re-check
the firewall rule and the Private profile (README section 4).

## 4. 2v2 checklist (4 laptops)
In the lobby: **1**/**2** team, **3**/**4**/**5** class, **R** ready. Two on RED, two on BLUE.
- [ ] All four appear in the lobby and in `list` on the server; READY is refused before a team is picked.
- [ ] Map vote: **V** cycles your vote; the lobby shows the pick, a preview and the votes per map.
      Majority wins; no votes or a tie with the server map -> the server map. Server log: `MAP_VOTE ...`.
- [ ] Match starts after the countdown when all four are READY (or type `start`); every laptop shows the
      same map, and the server log says `MATCH_START map <name>`.
- [ ] Players look like humanoids: torso and gun follow the mouse, feet swing while walking and stop when idle.
- [ ] Movement is smooth on every laptop; **F3** shows ping, packets/s and **0 prediction fixes**.
- [ ] Fog: enemies appear only in sight of you or a teammate, vanish behind walls; the carrier is always shown.
- [ ] **Tab** scoreboard: all 4 with team, class, K/D/C and ping.
- [ ] Combat: hits show damage numbers, your hits shake the screen, kills appear in the kill feed.
- [ ] **Q** abilities: Hacker EMP stuns, Enforcer firewall blocks shots and sight, Ghost dash.
- [ ] Turret: shoots intruders slowly (dodgeable); hold **E** 2 s near it -> "OFF 10", back online after 10 s.
- [ ] Core: hold **E** at the enemy terminal, carry it home -> score; killing the carrier drops it.
- [ ] Team chat (**Enter**) reaches teammates only; `say hello` on the server reaches everyone.
- [ ] Server `stats`: 20.0 Hz, 0 dropped snapshots. Optional load: `python -m tools.bot_swarm --host <A's IP> --count 5`.
- [ ] Match end: results screen on every laptop, back to the lobby afterwards.

## 5. Wi-Fi pull test (5 s)
During a match, on laptop B:
1. Turn Wi-Fi **off**, count 5 s, turn it **on** again.
2. B shows "Reconnecting..." and comes back as the **same player** (same name, team and K/D on Tab);
   a carried core was dropped, B respawns in its base.
3. Server log on A: `HOLD B ... slot kept 30 s`, then `RECONNECT B ... resumed with token`.

Notes: windows of up to 30 s resume the same player; after that B joins as a new player. If B's
retry arrives before the server noticed the old connection die, the server answers
`session_active` and B simply retries (backoff 1, 2, 4, 4... s): resuming can take up to ~10 s.
If the TCP connection survives a very short blip, B just carries on (no reconnect needed).
Same test without touching Wi-Fi: **F9** in the client, or `--simulate-drop-after 20 --drop-seconds 5`.

## 6. Admin console (laptop A)
`list`, `say <text>`, `stats`, `kick <name> [reason]` (that player can't resume with its token),
`start`, `end` (results say "ended by the server admin"), `map` (maps and votes), `map <name>` (sets the
server map and clears all votes; the next match uses it unless players vote again). Bad commands print
usage and never crash the server (`map moon` just prints the list).

## 7. Quick check per map (about 2 minutes each)
Set the map with `map <name>` (or vote), `start`, play one minute, `end`. On each: F3 shows **0 prediction
fixes**, `stats` shows 20.0 Hz, both teams spawn in their own base, and the turret stands on its pad.
| map | what to look at |
|---|---|
| `heist_v1` (Heist) | the original map; turret 150 px in front of the terminal |
| `server_farm` (Server Farm) | tight rack aisles: short sightlines, fog matters most; rooms above/below each base |
| `rooftops` (Rooftops) | open roofs and long lanes joined by a central bridge: fights at range, turrets matter |
| `vault_ring` (Vault Ring) | walled ring round a central plaza: the 2-tile side doors are the chokepoint, the outer edges the long way |

## 8. After the test
Keep `server_demo.log` and every `client_<name>.log` (timestamped connect, join, timeout, reconnect and STATS lines) as evidence.
