"""Tile maps shared by server (collision, spawns, bases) and client (drawing).

Nothing about the map is sent over the network: WELCOME names the map and both
sides build the same GameMap from this file.

Legend:  # wall   . floor   R/B team base floor (spawn + capture zone)   r/b team vault terminal
         q/p RED/BLUE turret pad (base floor; q and p are mirror images, like the map)
Only the left half is written out; the right half is its mirror image with
RED and BLUE swapped, so every map is fair by construction. A map without a turret pad
puts the turret TURRET_DISTANCE from the terminal toward the map centre.
"""
from __future__ import annotations

from common import config

_HEIST_V1_LEFT = (
    "########################",
    "#........#..............",
    "#........#.........##...",
    "#........#.........##...",
    "#..........##...........",
    "#..........##...........",
    "#..........##...........",
    "#..............####.....",
    "###..###................",
    "#RRRRRR#................",
    "#RRRRRR#.....##.........",
    "#RRRRRR#.....##.........",
    "#RRRRRR...............##",
    "#RrRRRR...............##",
    "#RrRRRR...............##",
    "#RRRRRR...............##",
    "#RRRRRR#.....##.........",
    "#RRRRRR#.....##.........",
    "#RRRRRR#................",
    "###..###................",
    "#..............####.....",
    "#..........##...........",
    "#..........##...........",
    "#..........##...........",
    "#........#.........##...",
    "#........#.........##...",
    "#........#..............",
    "########################",
)

_SERVER_FARM_LEFT = (  # 20 x 22 -> 40 x 22 tight indoor: rack aisles, rooms, short sightlines
    "####################",
    "#.........#.........",
    "#.##.##.#.#.##.##.#.",
    "#.##.##.#...##.##.#.",
    "#.##.##.#.#.##.##...",
    "#.........#.........",
    "###..######..###.###",
    "#RRRRRR#............",
    "#RRRRRR#..##.##.##..",
    "#RRRRRR...##.##.##..",
    "#RrRRqR.............",
    "#RrRRRR.............",
    "#RRRRRR...##.##.##..",
    "#RRRRRR#..##.##.##..",
    "#RRRRRR#............",
    "###..######..###.###",
    "#.........#.........",
    "#.##.##.#.#.##.##...",
    "#.##.##.#...##.##.#.",
    "#.##.##.#.#.##.##.#.",
    "#.........#.........",
    "####################",
)

_ROOFTOPS_LEFT = (  # 28 x 30 -> 56 x 30 open roofs, long lanes, low cover blocks
    "############################",
    "#..........................#",
    "#..........................#",
    "#...##..........##.........#",
    "#...##..........##.........#",
    "#..........#...............#",
    "#..........#.......#.......#",
    "#..................#.......#",
    "#..........................#",
    "#######.....###............#",
    "#RRRRR#.....###.......##....",
    "#RRRRR#...............##....",
    "#RRRRR......................",
    "#RrRqR.......#..............",
    "#RrRRR.......#..............",
    "#RRRRR......................",
    "#RRRRR#...............##....",
    "#RRRRR#.....###.......##....",
    "#######.....###............#",
    "#..........................#",
    "#..................#.......#",
    "#..........#.......#.......#",
    "#..........#...............#",
    "#...##..........##.........#",
    "#...##..........##.........#",
    "#..........................#",
    "#..........................#",
    "############################",
)

_VAULT_RING_LEFT = (  # 24 x 25 -> 48 x 25: a walled ring round a central plaza; side doors are the chokepoint
    "########################",
    "#.......................",
    "#.......................",
    "#...##.......###########",
    "#...##.......#..........",
    "#............#..........",
    "#............#..#######.",
    "#######......#..#.......",
    "#RRRRR#......#..#.......",
    "#RRRRR#......#..#..##...",
    "#RRRRR.......#..#..##...",
    "#RrRqR.......#..#.......",
    "#RrRRR..........#.......",
    "#RRRRR..........#.......",
    "#RRRRR.......#..#.......",
    "#RRRRR#......#..#..##...",
    "#RRRRR#......#..#.......",
    "#######......#..#.......",
    "#............#..#######.",
    "#............#..........",
    "#...##.......#..........",
    "#...##.......###########",
    "#.......................",
    "#.......................",
    "########################",
)

WALL = "#"
BASE_CHARS = {"RED": "Rrq", "BLUE": "Bbp"}     # tiles that count as a team's base
TERMINAL_CHARS = {"RED": "r", "BLUE": "b"}
TURRET_CHARS = {"RED": "q", "BLUE": "p"}
_MIRROR_SWAP = str.maketrans("RBrbqp", "BRbrpq")


def mirror_rows(left: tuple[str, ...]) -> tuple[str, ...]:
    """Build the full map: each left row + its reversed copy with team letters swapped."""
    return tuple(row + row[::-1].translate(_MIRROR_SWAP) for row in left)


MAPS: dict[str, tuple[str, ...]] = {          # the lobby vote cycles through them in this order
    "heist_v1": mirror_rows(_HEIST_V1_LEFT),
    "server_farm": mirror_rows(_SERVER_FARM_LEFT),
    "rooftops": mirror_rows(_ROOFTOPS_LEFT),
    "vault_ring": mirror_rows(_VAULT_RING_LEFT),
}
MAP_TITLES = {"heist_v1": "Heist", "server_farm": "Server Farm", "rooftops": "Rooftops", "vault_ring": "Vault Ring"}


class GameMap:
    """A parsed tile map with fast lookups for walls, bases and terminals."""

    def __init__(self, rows: tuple[str, ...], tile_size: int = config.TILE_SIZE, name: str = "") -> None:
        self.name = name
        self.rows = rows
        self.tile = tile_size
        self.cols = len(rows[0])
        self.row_count = len(rows)
        if any(len(row) != self.cols for row in rows):
            raise ValueError("map rows must all have the same length")
        self.width = self.cols * tile_size
        self.height = self.row_count * tile_size
        self.solid = {(c, r) for r, row in enumerate(rows) for c, ch in enumerate(row) if ch == WALL}

    def char_at_tile(self, col: int, row: int) -> str:
        """Tile character; anything outside the map counts as wall."""
        if 0 <= col < self.cols and 0 <= row < self.row_count:
            return self.rows[row][col]
        return WALL

    def is_solid_tile(self, col: int, row: int) -> bool:
        """True for walls and for everything outside the map."""
        return self.char_at_tile(col, row) == WALL

    def tile_of(self, x: float, y: float) -> tuple[int, int]:
        """The (col, row) of the tile containing a world point."""
        return int(x // self.tile), int(y // self.tile)

    def is_solid_at(self, x: float, y: float) -> bool:
        """True if the world point is inside a wall (or outside the map)."""
        return self.is_solid_tile(*self.tile_of(x, y))

    def in_base(self, team: str, x: float, y: float) -> bool:
        """True if the world point is on one of the team's base tiles."""
        return self.char_at_tile(*self.tile_of(x, y)) in BASE_CHARS[team]

    def tile_center(self, col: int, row: int) -> tuple[float, float]:
        return (col + 0.5) * self.tile, (row + 0.5) * self.tile

    def base_tiles(self, team: str) -> list[tuple[int, int]]:
        """Every tile of the team's base (used for drawing)."""
        return [(c, r) for r, row in enumerate(self.rows) for c, ch in enumerate(row) if ch in BASE_CHARS[team]]

    def spawn_points(self, team: str) -> list[tuple[float, float]]:
        """Centres of the team's base floor tiles (not the terminal)."""
        base_floor = BASE_CHARS[team][0]
        return [self.tile_center(c, r) for c, r in self.base_tiles(team) if self.rows[r][c] == base_floor]

    def terminal(self, team: str) -> tuple[float, float]:
        """World position of the team's vault terminal (centre of its terminal tiles)."""
        tiles = [(c, r) for c, r in self.base_tiles(team) if self.rows[r][c] == TERMINAL_CHARS[team]]
        xs = [self.tile_center(c, r)[0] for c, r in tiles]
        ys = [self.tile_center(c, r)[1] for c, r in tiles]
        return sum(xs) / len(xs), sum(ys) / len(ys)

    def turret_spot(self, team: str) -> tuple[float, float] | None:
        """Centre of the team's turret pad tile, or None if the map has none."""
        for r, row in enumerate(self.rows):
            c = row.find(TURRET_CHARS[team])
            if c >= 0:
                return self.tile_center(c, r)
        return None


def load_map(name: str) -> GameMap:
    """Build the named map; raises KeyError for an unknown name."""
    return GameMap(MAPS[name], name=name)
