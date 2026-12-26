"""Shared constants for Cyber Heist (server, client and bots).

Every tunable number lives here so no other module contains magic numbers.
"""
from __future__ import annotations

import string

# --- Protocol ---------------------------------------------------------------
PROTOCOL_VERSION = 13               # v3 reconnect/ERROR; v4 classes; v5 EMP+firewall; v6 input queue; v7 overtime; v8 unassigned team; v9 admin console; v10 scoreboard; v11 fog of war; v12 turrets; v13 maps + map vote
HEADER_SIZE = 4                    # 4-byte big-endian length prefix
MAX_PAYLOAD_BYTES = 64 * 1024      # 64 KB maximum JSON payload
TEXT_ENCODING = "utf-8"

# --- Network addresses ------------------------------------------------------
DEFAULT_BIND_HOST = "0.0.0.0"      # server listens on every interface
DEFAULT_PORT = 5555
DISCOVERY_PORT = 5556              # UDP LAN discovery (M3)
DISCOVERY_MAX_BYTES = 512          # biggest DISCOVER/OFFER datagram
DISCOVERY_TIMEOUT = 1.0            # client collects OFFERs this long per search
DISCOVERY_REFRESH = 2.0            # the server browser searches again this often
DISCOVERY_RATE_LIMIT = 10          # server answers one source IP at most this often per second (one search = ~3 datagrams)
DISCOVERY_MAX_SOURCES = 256        # per-IP limiter table is reset beyond this many senders
SERVER_NAME_MAX_LEN = 32
LISTEN_BACKLOG = 16
# Used only to ask the OS which interface it would route through (no packet is sent).
LAN_PROBE_ADDRESS = ("10.255.255.255", 1)

# --- Timing (seconds) -------------------------------------------------------
TICK_RATE = 20                     # server simulation + STATE broadcasts per second
TICK_INTERVAL = 1.0 / TICK_RATE
PING_INTERVAL = 1.0                # client heartbeat
HEARTBEAT_TIMEOUT = 8.0            # silence before either side gives up
HANDSHAKE_TIMEOUT = 5.0            # server waits this long for HELLO
CONNECT_TIMEOUT = 5.0              # client TCP connect timeout
STATS_INTERVAL = 5.0               # server STATS log period (also bot RTT log period)
SCOREBOARD_INTERVAL = 1.0          # SCOREBOARD message period during a match (Tab scoreboard)
ACCEPT_POLL_INTERVAL = 0.5         # accept() timeout so Ctrl+C is noticed
SHUTDOWN_FLUSH_TIMEOUT = 1.0       # time to let writer threads flush BYE on shutdown
ADMIN_QUEUE_MAX = 32               # admin console lines waiting for the game loop

# --- Reconnect (M3) -------------------------------------------------------------
RESUME_WINDOW = 30.0               # server keeps a dropped player's slot this long (game seconds)
RECONNECT_BACKOFF = (1.0, 2.0, 4.0)  # client retry delays; the last one repeats until the window ends
SESSION_DIR_NAME = ".cyber_heist"  # client saves its reconnect token in ~/.cyber_heist/

# --- Queues and rate limits -------------------------------------------------
SEND_QUEUE_SIZE = 64               # per-client server send queue (bounded)
STATE_QUEUE_LIMIT = 8              # STATE is dropped if this many messages already wait
CLIENT_SEND_QUEUE_SIZE = 64        # client outgoing queue
INPUT_SEND_RATE = TICK_RATE        # client sends one INPUT per server tick (and predicts one step per INPUT)
INPUT_RATE_LIMIT = 60              # server discards INPUT above this many per second
INPUT_QUEUE_MAX = 4                # per-player INPUT FIFO; one is applied per tick, the oldest dropped on overflow
RATE_LIMIT_WINDOW = 1.0            # sliding window for the INPUT and total-message limits
MESSAGE_RATE_LIMIT = 100           # all messages from one client per window (flood guard)
FLOOD_DISCONNECT_SECONDS = 3.0     # over the message limit this long without a pause -> ERROR flood + kick
RATE_LOG_INTERVAL = 2.0            # repeated rate-limit / bad-input warnings are summed up this often

# --- Players and teams ------------------------------------------------------
MAX_PLAYERS = 12
TEAMS = ("RED", "BLUE")
NAME_MIN_LEN = 1
NAME_MAX_LEN = 16
NAME_ALLOWED_CHARS = frozenset(string.ascii_letters + string.digits + "_-")
TOKEN_BYTES = 16                   # reconnect token length (used in M3)
PLAYER_SPEED = 260.0               # pixels per second
PLAYER_RADIUS = 18
MAX_REPORTED_RTT_MS = 60_000.0     # sanity limit for client-reported RTT

# --- World and map ----------------------------------------------------------
TILE_SIZE = 50                     # map tiles are 50x50 px
WORLD_WIDTH = 2400                 # 48 tiles
WORLD_HEIGHT = 1400                # 28 tiles
MAP_NAME = "heist_v1"              # both sides load this from common/map_data.py
COLLISION_EPSILON = 0.001          # keeps a player just outside the wall after a snap

# --- Combat (server rules) -------------------------------------------------
PLAYER_MAX_HP = 100
FIRE_COOLDOWN = 0.25               # seconds between shots
BULLET_SPEED = 900.0               # pixels per second
BULLET_LIFETIME = 1.0              # seconds before a bullet fizzles (900 px range)
BULLET_DAMAGE = 25                 # 4 hits to kill
BULLET_RADIUS = 4
BULLET_WALL_STEP = 8.0             # wall check spacing along a bullet's path (px)
# base turrets (one per base)
TURRET_DISTANCE = 150.0            # from the team's terminal toward the map centre
TURRET_RADIUS = 16                 # drawn size; shots start at its edge
TURRET_RANGE = 350.0               # shoots intruders this close (inside its base, in line of sight)
TURRET_FIRE_INTERVAL = 1.2         # seconds between shots
TURRET_BULLET_SPEED = 320.0        # px/s: slow enough to sidestep at 260 px/s
TURRET_BULLET_RANGE = 450.0        # px a turret shot flies before it fizzles
TURRET_DAMAGE = 20
TURRET_HACK_RADIUS = 60.0          # stand this close and hold E to hack an enemy turret
TURRET_BLIND_RADIUS = 80.0         # the turret can't aim this close: a hacker who got there is safe from it
TURRET_HACK_SECONDS = 2.0
TURRET_DISABLE_SECONDS = 10.0      # a hacked turret is off this long
VISION_RANGE = 500.0               # fog of war: a player sees enemies this far (with line of sight)
FOG_LOS_STEP = 16.0                # line-of-sight sample spacing (px); < a tile, so no wall is skipped
FRIENDLY_FIRE = False
RESPAWN_SECONDS = 3.0
SPAWN_PROTECTION = 1.0             # seconds of no damage after respawning

# --- Data cores (server rules) ---------------------------------------------
CORES_PER_VAULT = 3
DOWNLOAD_SECONDS = 2.0             # hold E this long on the enemy terminal
TERMINAL_RADIUS = 60.0             # how close to the terminal you must stand
CARRIER_SPEED_MULT = 0.85          # carrier moves 15% slower

# ---- classes (M3) ---- multipliers of PLAYER_MAX_HP, PLAYER_SPEED and download speed
CLASSES = {
    "hacker":   {"hp_mult": 1.0,  "speed_mult": 1.0,  "download_mult": 2.0, "ability": "emp"},
    "enforcer": {"hp_mult": 1.5,  "speed_mult": 0.8,  "download_mult": 1.0, "ability": "firewall"},
    "ghost":    {"hp_mult": 0.75, "speed_mult": 1.25, "download_mult": 1.0, "ability": "dash"},
}
DEFAULT_CLASS = "hacker"
DASH_SECONDS = 0.2                 # Ghost dash length...
DASH_SPEED_MULT = 2.5              # ...at this times the normal speed (~160 px)
DASH_COOLDOWN = 4.0                # seconds before Q works again
DASH_WHILE_CARRYING = False        # a Ghost carrying a core can't dash (Q does nothing)
EMP_COOLDOWN = 8.0                 # Hacker Q
EMP_SPEED = 600.0                  # px/s in flight
EMP_MIN_RANGE = 60.0               # throw distance is the mouse distance, clamped to this...
EMP_RANGE = 400.0                  # ...and this
EMP_RADIUS = 120.0                 # enemies this close to the burst are stunned
EMP_STUN_SECONDS = 1.0             # no moving, shooting, Q or E
EMP_DRAW_SECONDS = 0.4             # client: how long the burst ring is shown
FIREWALL_COOLDOWN = 15.0           # Enforcer Q
FIREWALL_SECONDS = 10.0            # how long a firewall stands
FIREWALL_DISTANCE = 90.0           # px in front of the player: the centre tile of the wall
FIREWALL_LENGTH = 3                # tiles, across the facing direction (odd number)
CORE_RADIUS = 10.0
CORE_PICKUP_RADIUS = PLAYER_RADIUS + CORE_RADIUS   # touching distance for a dropped core
CORE_AUTO_RETURN = 15.0            # a dropped core returns to its vault after this long
CORE_RESPAWN_SECONDS = 5.0         # a captured core reappears in its vault after this long

# --- Match flow (server rules) ---------------------------------------------
MATCH_SECONDS = 300.0              # 5-minute match (server --match-seconds overrides for testing)
OVERTIME_SECONDS = 120.0           # tie at 0:00: next capture wins, at most this long, then DRAW
LOBBY_COUNTDOWN = 5.0              # countdown once everyone is READY
RESULTS_SECONDS = 10.0             # results screen, then back to the lobby
MIN_PLAYERS_TO_START = 2           # server --min-players overrides
MAX_TEAM_IMBALANCE = 1             # TEAM_SELECT may not put a team more than 1 player ahead
MVP_CAPTURE_POINTS = 100
MVP_RETURN_POINTS = 30
MVP_KILL_POINTS = 10

# --- Team chat ----------------------------------------------------------------
CHAT_MAX_LEN = 120                 # characters, after trimming spaces
CHAT_RATE_LIMIT = 5                # messages per window per player (flood guard)
CHAT_RATE_WINDOW = 5.0             # seconds

# --- Client rendering -------------------------------------------------------
INTERP_DELAY = 0.1                 # draw the world 100 ms in the past (2 snapshots of slack)
SNAPSHOT_BUFFER_SIZE = 30          # STATEs kept for interpolation (1.5 s)
INTERP_SNAP_DISTANCE = 120.0       # a bigger move between two snapshots is a teleport: no blending
CLOCK_OFFSET_DRIFT = 0.02          # how fast the server-clock estimate follows rising latency
PREDICTION_MAX_PENDING = 64        # unacknowledged inputs kept for replay (3 s at 20/s)
PREDICTION_SMOOTHING = 0.1         # s: a correction is blended away over about this long
PREDICTION_EPSILON = 0.5           # px: STATE rounds x/y to 0.1 px, so smaller differences are not corrections
SCREEN_WIDTH = 1280
NET_PANEL_WIDTH = 330              # F3 network panel
NET_METER_INTERVAL = 1.0           # F3 packets/s and KB/s are measured over this long
SCREEN_HEIGHT = 720
CLIENT_FPS = 60
GRID_SIZE = 100
FONT_SIZE = 18
HUD_FONT_SIZE = 20
ERROR_SCREEN_SECONDS = 6.0
EVENT_FEED_SECONDS = 5.0
EVENT_FEED_MAX = 5
COLOR_BACKGROUND = (14, 16, 24)
COLOR_GRID = (30, 34, 48)
COLOR_TEXT = (230, 230, 240)
COLOR_HUD_BG = (0, 0, 0)
COLOR_ERROR = (255, 90, 90)
COLOR_SELF_RING = (255, 255, 255)
COLOR_WALL = (52, 58, 82)
COLOR_WALL_EDGE = (95, 105, 150)
COLOR_TERMINAL = (255, 220, 90)
BASE_FLOOR_COLORS = {"RED": (48, 22, 30), "BLUE": (20, 30, 56)}
TEAM_COLORS = {"RED": (235, 70, 80), "BLUE": (70, 140, 255)}
COLOR_HP_BACK = (60, 20, 20)
COLOR_HP = (90, 220, 110)
COLOR_SHIELD = (180, 240, 255)
COLOR_DEAD = (90, 90, 100)
HP_BAR_WIDTH = 36
HP_BAR_HEIGHT = 4
COLOR_HP_MID = (240, 200, 80)      # HP bar colour at or below half
COLOR_HP_LOW = (240, 80, 70)       # ... and at or below a quarter
# player look (client/player_sprite.py)
NAME_FONT_SIZE = 18
PLAYER_OUTLINE_WIDTH = 1.5         # team-colour outline round every body part (px)
ENFORCER_OUTLINE_WIDTH = 2.5       # the tank gets a heavier outline
PLAYER_BODY_SHADE = 0.35           # body fill = this much team colour, the rest background
COLOR_BARREL = (185, 192, 208)       # the gun: light metal, reads on the dark floor
HIT_FLASH_SECONDS = 0.15           # white flash when HP drops
# humanoid player look (client drawing only)
HUMAN_AIM_STEPS = 64               # cached upper-body rotations (5.6 deg apart: gun tip within ~2 px of the aim)
HUMAN_SUPERSAMPLE = 2              # upper bodies are drawn at 2x, then rotated and smoothed down once
HUMAN_STRIDE = 40.0                # px walked per full left-right leg cycle
HUMAN_FOOT_SWING = 11.0            # px a foot swings forward/back while walking
HUMAN_IDLE_SPEED = 25.0            # px/s: slower than this counts as standing still
HUMAN_WALK_BLEND = 10.0            # per second: how fast the leg swing fades in/out
COLOR_BOOT = (38, 42, 56)
COLOR_VISOR = (150, 235, 255)
DEATH_FADE_SECONDS = 0.5           # the body fades out where the player died
SPAWN_FADE_SECONDS = 0.4           # ... and fades in at the respawn point
CARRIER_PULSE_HZ = 1.5             # carrier ring and glow pulse rate
CARRIER_GLOW_ALPHA = (50, 150)     # glow alpha range over a pulse
KILL_FEED_MAX = 5
COLOR_CORE = (120, 255, 200)
COLOR_EMP = (150, 200, 255)
COLOR_STUN = (255, 255, 120)
COLOR_PROGRESS = (255, 220, 90)
COLOR_OVERTIME = (255, 150, 60)
SCOREBOARD_WIDTH = 680            # Tab panel, px
FOG_SHADE_ALPHA = 120              # darkness outside my team's vision circles (0-255)
TURRET_SHOT_DRAW_RADIUS = 7        # turret shots are drawn bigger than gun bullets
COLOR_TURRET_BASE = (40, 44, 60)
# polish (client only)
SOUND_DIR = "assets/sounds"        # made by python -m tools.make_sounds; missing files are just silent
SOUND_VOLUME = 0.5
MINIMAP_SCALE = 0.1                # 2400x1400 map -> 240x140 px, top-right corner
MINIMAP_MARGIN = 10
MINIMAP_ALPHA = 210
KILL_FEED_TOP = 2 * MINIMAP_MARGIN + 140 + 6   # default (heist_v1); in a match the feed starts below the minimap
KILL_FEED_GAP = 6                  # px between the minimap and the kill feed
LOBBY_PREVIEW_SCALE = 0.05         # lobby map preview: 2400x1400 map -> 120x70 px
DAMAGE_NUMBER_SECONDS = 0.8        # floating "-25" over a hit player
DAMAGE_NUMBER_RISE = 30            # px it floats up over that time
COLOR_DAMAGE = (255, 240, 200)     # damage I deal / anyone takes
COLOR_DAMAGE_ME = (255, 90, 90)    # damage I take
SHAKE_SECONDS = 0.25               # screen shake when I'm hit (drawing only, aim is not shaken)
SHAKE_PIXELS = 6
GLOW_BLUR = 4                      # neon glow: shrink by this factor and scale back up = a soft blur
GLOW_ALPHA = 150                   # strength of the additive neon glow
COLOR_TURRET_OFF = (110, 110, 125)
COLOR_HACK = (150, 120, 255)
OVERTIME_BANNER_SECONDS = 3.0      # big "OVERTIME" text in the middle when it starts
COLOR_PROGRESS_BACK = (60, 60, 70)
PROGRESS_BAR_WIDTH = 60
PROGRESS_BAR_HEIGHT = 8
CARRIER_RING_RADIUS = 30
VAULT_CORE_SPACING = 22            # how far apart vault cores are drawn around the terminal
EDGE_ARROW_MARGIN = 24             # off-screen carrier arrows sit this far inside the screen edge
EDGE_ARROW_SIZE = 14
CHAT_LOG_MAX = 6                   # chat lines shown
CHAT_LOG_SECONDS = 12.0            # chat lines fade after this long (always shown while typing)
COLOR_CHAT_BOX = (20, 24, 36)
KILL_FEED_SECONDS = 6.0

# --- Bots -------------------------------------------------------------------
BOT_INPUT_RATE = 20                # bot INPUT messages per second
BOT_TEAM_RETRY = 1.0               # an unassigned bot asks for a team again after this long (refused: unbalanced)
BOT_TURN_MIN = 0.5                 # bots pick a new direction every 0.5-2 s
BOT_TURN_MAX = 2.0
BOT_IDLE_CHANCE = 0.15             # chance a bot stands still for one turn
BOT_START_STAGGER = 0.1            # delay between bot connections
BOT_SHOOT_RANGE = 600.0            # bots fire at the nearest enemy within this distance
BOT_CHASE_CHANCE = 0.6             # chance a new direction heads toward the nearest enemy
BOT_ARRIVE_RADIUS = 25.0           # a bot is "at" its goal within this distance
BOT_STEER_DEADZONE = 8.0           # ignore an axis when the goal is this close on it
BOT_STUCK_CHECK = 0.5              # how often a bot checks whether it is stuck on a wall
BOT_STUCK_DISTANCE = 3.0           # moved less than this since the last check = stuck
BOT_FIREWALL_RANGE = 250.0         # Enforcer bots put up a firewall when an enemy is this close
BOT_ESCAPE_SECONDS = 0.7           # walk a random way for this long to get unstuck
