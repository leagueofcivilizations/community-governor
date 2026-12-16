"""Translate the catalog once. Fixed units and ranges: rules §§1, 3, 11, 17–18."""

from collections import defaultdict
from dataclasses import dataclass
from itertools import product
from math import inf, prod


FIXED_POINT = 256
SIGHT = 16
FORAGE_REACH = 3
FOUNDER_AGE = 18
ADULT = 16
RETIRE = 55
CHILD_BAND = 2
YEAR_DAYS = 365
BUILD_PROGRESS = 100
CHILD_BASE = 0.4
ADULT_DRAIN = ((45, 1), (50, 0.95), (RETIRE, 0.85))
ELDER_DRAIN = 0.8


@dataclass(frozen=True)
class Project:
    name: str
    inputs: tuple[tuple[int, int], ...]
    tools: tuple[int, ...]
    output: int
    cost: int
    stations: tuple = ()


@dataclass(frozen=True)
class Crop:
    item: int
    terrain: frozenset
    sow: tuple[int, int]
    harvest: tuple[int, int]
    seeds: int
    capacity: int
    cut: int
    growth: tuple[tuple[int, int], ...]
    maturity: int
    untended: float


class Content:
    def __init__(self, data):
        self.data = data
        calendar = data['calendar']
        self.year = calendar['year_ticks']
        self.season = calendar['season_ticks']
        self.period = calendar['meal_ticks']
        self.day = self.year / YEAR_DAYS
        minute = data['body_clock']['ticks_per_second'] * 60
        rates = data['rates']
        self.drain = rates['food_drain_fp'] / FIXED_POINT
        self.rest = rates['stamina_rest_fp'] / FIXED_POINT
        self.idle = rates['stamina_idle_fp'] / FIXED_POINT
        self.energy = data['stat_maxes']['stamina']
        self.carry = data['carry']['limit']
        self.free_load = self.carry * data['carry']['free_share']
        self.regen = sorted((row['below'], row['factor']) for row in data['stomach']['regen'])
        self.hungry = self.regen[-1][0]
        self.walk_ticks = data['body_clock']['walk_ticks']
        self.meal = data['metabolism']['meal_food']
        self.full = data['metabolism']['food_max']
        self.activity = rates['activity_food_mult']
        self.rations = data['metabolism']['rations']
        self.reach = data['metabolism']['store_reach']
        self.rot = data['spoilage']['rot_below']
        self.birth = data['population']['raise']['nutrition']
        self.birth_range = data['population']['raise']['stone_range']
        self.loaded_ticks = self.walk_ticks * data['carry']['full_pace']
        self.costs = data['action_costs']
        fish = data['stocks']['fish']
        self.shore = fish['shore_range']
        self.weather_period = round(data['weather']['period_minutes'] * minute)
        terrain = {row['name']: row['id'] for row in data['terrain']}
        self.water = {terrain[name] for name in fish['k_per_tile']}
        self.steps = {row['id']: row['move_cost'] for row in data['terrain'] if row['passable']}
        self.land = self.steps.keys() - self.water

        items = data['items']
        self.ids = {row['key']: row['id'] for row in items}
        self.stone = self.ids['founding_stone']
        self.names = {row['id']: row['key'] for row in items}
        self.weight = {row['id']: row['weight'] for row in items}
        self.stack = {row['id']: row['max_stack'] for row in items}
        self.food = {row['id']: row['nutrition'] for row in items if row['nutrition']}
        self.life = {row['id']: row.get('half_life_minutes', inf) * minute for row in items}
        self.habitat = defaultdict(set)
        self.resources = {}
        for resource in data['resources']:
            item = self.ids[resource['item']]
            for name in resource['terrain']:
                tile = terrain[name]
                self.habitat[item].add(tile)
                self.resources[item, tile] = resource
        self.staple = max(self.food.keys() & self.habitat.keys(),
                          key=lambda item: (self.worth(item, self.year), -item))
        self.wild = self.food.keys() & self.habitat.keys()

        tags = defaultdict(set)
        for row in items:
            for tag in row['tags']:
                tags[tag].add(row['id'])

        def matches(tag):
            return (self.ids[tag],) if tag in self.ids else sorted(tags[tag])

        def materials(row):
            choices = []
            for part in row['materials']:
                choices.append([(item, part['count']) for item in matches(part['tag'])])
            return product(*choices)

        self.builds = {}
        for row in data['builds']:
            if not row['min_skill'] and row['progress'] <= BUILD_PROGRESS:
                project = Project(row['name'], next(materials(row)), (), 1, rates['build_act'])
                for tag in [row['name'], *row['tags']]:
                    self.builds.setdefault(tag, project)
        self.storage = self.builds['storage']
        self.recipes = defaultdict(list)
        for row in data['recipes']:
            if row['min_skill'] or row.get('firings'):
                continue
            needs = list(row.get('tools') or [])
            if row.get('station') and row['station'] not in needs:
                needs.append(row['station'])
            stations = tuple(self.builds[tag] for tag in needs if tag in self.builds)
            tools = product(*(matches(tag) for tag in needs if tag not in self.builds))
            for inputs, carried in product(materials(row), tools):
                project = Project(row['name'], inputs, carried, row['output_qty'],
                                  row['stam_cost'] or rates['craft_act'], stations)
                self.recipes[self.ids[row['output']]].append(project)

        self.crops = {}
        self.tending = round(data['farming']['tend_minutes'] * minute)
        for key, row in data['farming']['crops'].items():
            if row['annual']:
                spring = calendar['seasons'].index(row['sow_in'][0]) * self.season
                harvest = tuple(meal * self.period for meal in row['harvest_meals'])
                growth = tuple((index * self.season, (index + 1) * self.season)
                               for index, name in enumerate(calendar['seasons']) if name in row['grow_in'])
                item = self.ids[key]
                self.crops[item] = Crop(item, frozenset(terrain[name] for name in row['terrain']),
                                        (spring, spring + self.season), harvest, row['max_seed'],
                                        row['capacity'], row['reap_per_act'], growth,
                                        row['grow_seasons'] * self.season, data['farming']['untended_growth'])

        def value(chain):
            units = prod(recipe.output / recipe.inputs[0][1] for _, recipe in chain)
            return units * self.worth(chain[-1][0], self.year)

        self.chain = max((path for food in sorted(self.food) for path in self.paths(food) if path),
                         key=value)
        self.crop = self.crops[self.chain[0][1].inputs[0][0]]

    def paths(self, item, seen=()):
        """Walk single-stream starter recipes backwards; return them in work order."""
        if item in self.crops:
            yield ()
        elif item not in seen:
            for recipe in self.recipes[item]:
                if len(recipe.inputs) != 1 or not all(self.recipes[tool] for tool in recipe.tools):
                    continue
                for path in self.paths(recipe.inputs[0][0], (*seen, item)):
                    yield (*path, (item, recipe))

    def worth(self, item, age):
        freshness = 2 ** (-age / self.life[item])
        return self.food.get(item, 0) * freshness if freshness >= self.rot else 0

    def recovery(self, age, food):
        hunger = next((factor for edge, factor in self.regen if food < edge), 1)
        return hunger * next((factor for edge, factor in ADULT_DRAIN if age < edge), ELDER_DRAIN)

    def consumption(self, age):
        """Rules §18: band midpoints, not a continuous birthday curve."""
        if age < ADULT:
            midpoint = int(age // CHILD_BAND) * CHILD_BAND + CHILD_BAND / 2
            return self.drain * (CHILD_BASE + (1 - CHILD_BASE) * midpoint / ADULT)
        for edge, factor in ADULT_DRAIN:
            if age < edge:
                return self.drain * factor
        return self.drain * ELDER_DRAIN
