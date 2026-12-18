"""A remembered map. Disappearance from sight is not depletion."""

from collections import defaultdict
from copy import copy
from dataclasses import dataclass, field
from math import ceil

from governor.content import FORAGE_REACH, SIGHT
from .stock import Granary, Stock


CELL = SIGHT
STRIDE = SIGHT // 2
HORIZON = 6 * SIGHT


def point(data):
    return data['x'], data['y']


def distance(first, second):
    return max(abs(first[0] - second[0]), abs(first[1] - second[1]))


def square(center, radius, stride=1):
    left, top = center
    for row in range(top - radius, top + radius + 1, stride):
        for column in range(left - radius, left + radius + 1, stride):
            yield column, row


class Coverage:
    """Count overlapping Chebyshev balls on a bounded map by corner differences."""

    def __init__(self, center, radius):
        self.left = center[0] - radius
        self.top = center[1] - radius
        self.size = 2 * radius + 1
        self.rows = [[0] * (self.size + 1) for _ in range(self.size + 1)]

    def add(self, tile, radius):
        col, row = tile[0] - self.left, tile[1] - self.top
        left, right = max(0, col - radius), min(self.size, col + radius + 1)
        top, bottom = max(0, row - radius), min(self.size, row + radius + 1)
        if left < right and top < bottom:
            self.rows[top][left] += 1
            self.rows[top][right] -= 1
            self.rows[bottom][left] -= 1
            self.rows[bottom][right] += 1

    def count(self):
        above = [0] * self.size
        for row in self.rows[:self.size]:
            running = 0
            for col in range(self.size):
                running += row[col]
                row[col] = running + above[col]
            above = row

    def __getitem__(self, tile):
        return self.rows[tile[1] - self.top][tile[0] - self.left]


@dataclass(slots=True)
class Node:
    ident: int
    pos: tuple
    item: int
    qty: int
    seen: int
    visible: bool = True
    reported: int = field(init=False)

    def __post_init__(self):
        self.reported = self.qty


@dataclass(slots=True)
class Field:
    pos: tuple
    seeds: int = 0
    capacity: int = 0
    standing: int = 0
    cut: int = 0
    harvested: bool = False
    busy: bool = False
    renew: int = 0
    approach_cost: float = 0
    deferred: int = 0


class World:
    def __init__(self, content):
        self.content = content
        self.tiles = {}
        self.visited = set()
        self.surveyed = set()
        self.blocked = set()
        self.rejected_stones = set()
        self.nodes = {}
        self.cells = defaultdict(dict)
        self.soil = defaultdict(set)
        self.buildings = {}
        self.claimed = set()
        self.crossings = {}
        self.occupied = set()
        self.field_ids = {}
        self.centers = set()
        crop = content.crop
        cuts = ceil(crop.seeds * crop.capacity / crop.cut)
        travel = content.energy - cuts * content.costs['reap']['stamina']
        self.stride_cost = max(content.steps[tile] for tile in crop.terrain)
        self.radius = int(travel / (2 * self.stride_cost))
        self.tick = 0
        self.calendar_offset = 0
        self.reset_district()

    def calendar_tick(self, tick=None):
        """World calendar tick (differs from sim_tick on restored live worlds)."""
        return (self.tick if tick is None else tick) + self.calendar_offset

    def phase(self, tick=None):
        return self.calendar_tick(tick) % self.content.year

    def district(self, home):
        """Share terrain, sightings and claims, never stores or field orders."""
        district = copy(self)
        district.reset_district()
        district.stone = self.stone
        district.home = home
        return district

    def reset_district(self):
        self.fields = {}
        self.plots = []
        self.plots_ready = False
        self.stone = None
        self.home = None
        self.store = Stock(self.content)
        self.cache = Stock(self.content)
        self.cache_pos = None
        self.granary = Granary(self.content, self.store)
        self.built = False
        self.travel_ticks = 0
        self.refill = 0

    def terrain(self, chunk):
        self.plots.clear()
        self.plots_ready = False
        for offset, row in enumerate(chunk['tiles']):
            top = chunk['y'] + offset
            self.tiles.update(((chunk['x'] + index, top), tile) for index, tile in enumerate(row))
            for index, tile in enumerate(row):
                if tile in self.content.crop.terrain:
                    col = chunk['x'] + index
                    self.soil[col // CELL, top // CELL].add((col, top))

    def observe(self, event, tick):
        ident = event['id']
        kind = event['type']
        if kind == 'appeared':
            data = event['data']
            pos = point(data)
            if event['entity'] == 'building':
                self.buildings[ident] = pos
                if data.get('passable') is False:
                    self.blocked.add(pos)
            elif event['entity'] == 'resource' and event['name'] in self.content.ids:
                item = self.content.ids[event['name']]
                if item == self.content.crop.item and pos in self.fields:
                    plot = self.field_ids[ident] = self.fields[pos]
                    plot.standing = data['stock']
                    return
                self.occupied.add(pos)
                if ident in self.nodes:
                    node = self.nodes[ident]
                    node.visible = True
                    self.stock_change(node, data['stock'], tick)
                else:
                    node = Node(ident, pos, item, data['stock'], tick)
                    self.nodes[ident] = node
                    self.cells[pos[0] // CELL, pos[1] // CELL, item][ident] = node
        elif ident in self.field_ids:
            if kind == 'stock':
                self.field_ids[ident].standing = event['data']['stock']
            elif kind in ('disappeared', 'destroyed'):
                del self.field_ids[ident]
        elif ident in self.nodes:
            node = self.nodes[ident]
            if kind == 'stock':
                self.stock_change(node, event['data']['stock'], tick)
            elif kind == 'disappeared':
                node.seen = tick
                node.visible = False

    def stock_change(self, node, qty, tick):
        """Count only observed increases, never scouting discoveries or predicted refills."""
        if (qty > node.reported and self.home and node.item == self.content.staple
                and distance(node.pos, self.home) <= HORIZON):
            self.refill += qty - node.reported
        node.seen = tick
        node.qty = node.reported = qty

    def nearby(self, pos, items, radius=HORIZON):
        left, top = pos
        for row in range((top - radius) // CELL, (top + radius) // CELL + 1):
            for col in range((left - radius) // CELL, (left + radius) // CELL + 1):
                for item in items:
                    bucket = self.cells.get((col, row, item))
                    if bucket:
                        for node in bucket.values():
                            if distance(pos, node.pos) <= radius:
                                yield node

    def available(self, node):
        """Use actual sightings; revisit unseen seasonal patches after regrowth."""
        if node.visible:
            return node.qty
        rule = self.content.resources.get((node.item, self.tiles.get(node.pos)))
        if not rule:
            return node.qty
        year = self.content.year
        if 'ripe_ticks' in rule:
            now = self.calendar_tick()
            seen = self.calendar_tick(node.seen)
            for start, end in rule['ripe_ticks']:
                if (now - end) // year > (seen - end) // year:
                    return rule['stock']
        elif self.tick - node.seen >= rule['half_ticks']:
            return max(node.qty, rule['stock'] // 2)
        return node.qty

    def approach(self, pos, target, reach=FORAGE_REACH):
        if distance(pos, target) <= reach:
            return pos
        choices = (tile for tile in square(target, reach)
                   if tile not in self.blocked and self.tiles.get(tile) in self.content.steps)
        return min(choices, key=lambda tile: (distance(pos, tile),
                                              self.content.steps[self.tiles[tile]],
                                              distance(target, tile)), default=None)

    def survey(self, pos):
        if pos not in self.surveyed:
            self.surveyed.add(pos)
            self.visited.update(square(pos, SIGHT))

    def frontier(self, pos, habitat):
        """Sample candidate sight squares; prefer new habitat per walking step."""
        def score(tile):
            new = [spot for spot in square(tile, SIGHT, STRIDE) if spot not in self.visited
                   and self.tiles.get(spot) in self.content.land]
            match = sum(self.tiles.get(spot) in habitat for spot in new)
            return (len(new) + match * (2 * SIGHT // STRIDE + 1)) / distance(pos, tile)

        choices = (tile for tile in square(pos, 2 * SIGHT, STRIDE)
                   if tile != pos and tile not in self.blocked and self.tiles.get(tile) in self.content.land
                   and (not self.home or distance(tile, self.home) <= HORIZON))
        best, target = max(((score(tile), tile) for tile in choices), default=(0, None))
        return target if best else None

    def site(self, pos):
        """Put arable tiles in meal range; keep the wild district in walking range."""
        nodes = list(self.nearby(pos, (self.content.staple,)))
        habitat = self.content.habitat[self.content.staple]

        def score(tile):
            reach = self.content.shore
            water = any(self.tiles.get(spot) in self.content.water for spot in square(tile, reach))
            nearby = sum(SIGHT / max(FORAGE_REACH, distance(tile, node.pos)) for node in nodes)
            suitable = sum(self.tiles.get(spot) in habitat for spot in square(tile, SIGHT, STRIDE))
            plots = sum(self.arable(spot) for spot in square(tile, self.content.reach))
            return suitable + nearby + (water + plots) * FORAGE_REACH - distance(pos, tile) / SIGHT

        sites = [tile for tile in square(pos, SIGHT) if self.tiles.get(tile) in self.content.land
                 and tile not in self.blocked and tile not in self.rejected_stones]
        if not sites:
            return None, None
        home = max(sites, key=score)
        stone = min((tile for tile in square(home, self.content.reach)
                     if tile != home and tile not in self.blocked and tile not in self.rejected_stones
                     and self.tiles.get(tile) in self.content.land), key=self.arable, default=None)
        return (home, stone) if stone else (None, None)

    def arable(self, tile):
        return tile not in self.occupied and self.tiles.get(tile) in self.content.crop.terrain

    def annex(self, home=None):
        home = home or self.home
        sites = (tile for tile in square(home, self.content.reach)
                 if tile != home and tile not in self.blocked and tile not in self.granary.bins
                 and tile not in self.granary.kitchens
                 and self.tiles.get(tile) in self.content.land)
        return min(sites, key=self.arable, default=None)

    def field_sites(self):
        others = self.centers - {self.home}
        return (tile for tile in square(self.home, self.radius) if self.arable(tile)
                and tile not in (self.home, self.stone) and tile not in self.blocked
                and all(distance(center, tile) > self.radius for center in others))

    def settlement(self, districts, plots, reach=None):
        """Only a neighbor of starter soil can serve the first planting."""
        reach = self.radius if reach is None else reach
        serves = Coverage(self.home, HORIZON)
        for spot in self.nearby_soil(self.home, HORIZON + reach):
            if spot not in self.occupied and spot not in self.blocked:
                serves.add(spot, reach)
        serves.count()
        excluded = Coverage(self.home, HORIZON)
        for district in districts:
            if distance(self.home, district.home) > HORIZON + 2 * self.radius:
                continue
            sites = set(district.field_sites()) | district.fields.keys() | {district.home}
            for site in sites:
                excluded.add(site, self.radius)
        excluded.count()
        nearest = HORIZON
        candidates = []
        for tile in square(self.home, HORIZON):
            if serves[tile] < plots or excluded[tile] or tile in self.blocked:
                continue
            steps = distance(self.home, tile)
            if (steps > nearest or self.tiles.get(tile) not in self.content.land
                    or serves[tile] - self.arable(tile) < plots):
                continue
            nearest = steps
            candidates.append((steps, tile))

        def rank(tile):
            land = [distance(tile, spot) for spot in self.nearby_soil(tile, self.radius)
                    if spot != tile and spot not in self.occupied and spot not in self.blocked]
            return min(land), -len(land), tile

        return min((tile for steps, tile in candidates if steps == nearest), key=rank, default=None)

    def nearby_soil(self, tile, radius):
        left, top = tile
        for row in range((top - radius) // CELL, (top + radius) // CELL + 1):
            for col in range((left - radius) // CELL, (left + radius) // CELL + 1):
                for pos in self.soil.get((col, row), ()):
                    if distance(tile, pos) <= radius:
                        yield pos

    def farmland(self):
        """Reach is a charged round trip plus cutting a full starter plot."""
        if not self.plots and not self.plots_ready:
            self.plots = sorted(self.field_sites(),
                                key=lambda tile: (distance(self.home, tile), self.content.steps[self.tiles[tile]]))
            self.plots_ready = True
        return next((tile for tile in self.plots if tile not in self.fields and tile not in self.blocked
                     and tile not in self.occupied), None)
