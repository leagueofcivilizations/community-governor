"""One pantry, one plan per calendar meal. Jobs do not choose priorities."""

from collections import deque
from math import ceil

from governor import jobs
from governor.content import CHILD_BAND, FORAGE_REACH, Project
from governor.world import HORIZON, SIGHT, distance, square
from . import trips
from .buffers import Buffers
from .farm import Farm
from .founding import commission, reinforce
from .labor import Labor
from .lineage import Lineage
from .roster import Roster


RESERVE_YEARS = 1
FLOW_YEARS = CHILD_BAND


class FoodFlow:
    """Subtract cumulative counters one child age band apart, without scanning history."""

    def __init__(self, content):
        self.content = content
        self.samples = deque(maxlen=FLOW_YEARS * content.year // content.period + 1)
        self.deposits = self.meals = self.baked = self.withdrawals = 0
        self.crop = self.annex_meals = self.annex_draw = 0
        self.basal = self.worker_days = 0
        self.delivered = self.consumed = self.production = 0
        self.meal_cost = 1

    def deposit(self, value, baked=False):
        self.deposits += value
        if baked:
            self.baked += value

    def accrue(self, now, elapsed, rate, hands, meal=False):
        self.worker_days += hands * elapsed / self.content.day
        self.basal += rate * elapsed
        if not self.samples or meal or now % self.content.period == 0:
            self.samples.append((now, self.deposits, self.meals, self.basal, self.worker_days,
                                 self.baked, self.withdrawals, self.crop, self.annex_meals))

    def measure(self, now, basal_since_plan):
        """Include the trip just landed, but never annualize less than one harvest."""
        start, deposits, consumed, drain, labor, baked, withdrawals, crop, annex = self.samples[0]
        seasons = max(self.content.year, now - start) / self.content.season
        wild = self.deposits - deposits - (self.baked - baked) - (self.withdrawals - withdrawals)
        meals = self.meals - consumed
        basal = self.basal + basal_since_plan - drain
        days = self.worker_days - labor
        self.harvest = (self.crop - crop) / seasons
        self.annex_draw = (self.annex_meals - annex) / seasons
        self.delivered = wild / seasons + self.harvest
        self.consumed = meals / seasons
        self.production = max(0, wild) / days if days else 0
        self.meal_cost = max(1, meals / basal) if basal else 1


class Town:
    def __init__(self, world, people, obs):
        self.world = world
        self.content = world.content
        self.people = people
        self.members = {}
        self.roster = Roster(self)
        self.lineage = Lineage(self)
        self.expedition = None
        self.next_commission = 0
        self.arrivals = set()
        self.obs = obs
        self.crew = set()
        self.waiting = set()
        self.builder = None
        self.parent = None
        self.next_plan = 1
        self.checked = 0
        self.rate = self.content.drain
        self.stock = self.target = self.reserve = 0
        self.flow = FoodFlow(world.content)
        self.buffers = Buffers(world.content, RESERVE_YEARS * world.content.year)
        self.farm = Farm(self, FLOW_YEARS)
        self.labor = Labor(self)
        self.last_plan = 1
        self.prev_plan = 1
        self.ration = 'full'
        self.order = 'full'

    def crossed(self, tick, span):
        offset = self.world.calendar_offset if span >= self.content.season else 0
        now = tick + offset - 1
        prev = self.prev_plan + offset - 1
        return now % span == 0 or now // span > prev // span

    def plan(self, tick, towns=()):
        world, content = self.world, self.content
        self.next_plan = tick + content.period - (tick - 1) % content.period
        now = tick - 1
        self.prev_plan = self.last_plan
        elapsed = max(0, tick - self.last_plan)
        meal = self.crossed(tick, content.period)
        season = self.crossed(tick, content.season)
        self.flow.accrue(now, elapsed, self.rate, len(self.crew), meal=meal)
        self.last_plan = tick
        if world.cache.stacks:
            before = world.cache.count[content.staple]
            world.cache.expire(now)
            if self.expedition:
                self.expedition.expired += before - world.cache.count[content.staple]
        stored = self.stock = world.granary.food(now)
        if self.obs and self.obs.totals['births']:
            self.obs.add('pantry_checks', 1)
            self.obs.add('pantry_empty', int(not stored))
        workers = self.roster.plan(tick, FLOW_YEARS)
        if season:
            self.stock += sum(person.pack.food(now) for person in self.members.values())
        self.forecast(tick)
        if self.expedition:
            workers = [slot for slot in workers if self.people.slots[slot] not in self.expedition.party]
        self.plan_crew(workers, stored, elapsed)
        if towns and world.built:
            self.lineage.plan(tick, workers)
            if not self.expedition:
                self.expedition = reinforce(self, towns) or commission(self, towns)
        value, _, _ = world.granary.best(tick)
        if not value and workers:
            value = self.people.slots[workers[0]].pack.best(tick)[0]
        self.order = self.meal_share(value)
        if self.waiting and meal:
            self.recall(tick)

    def recall(self, tick):
        """Station crews wake on allocation. Call only enough substitutes for openings."""
        free = sorted(self.waiting.difference(self.farm.assignments))
        needed = self.crew | {self.builder}
        if self.expedition:
            needed.update(free)
        else:
            places = 1 + int(self.order != self.ration)
            parents = [slot for slot in free if self.roster.relief(slot)] if self.farm.offer_ticks else free
            needed.update(parents[:places])
            for stage, (_, recipe) in reversed(self.farm.lines.items()):
                if stage.crew:
                    places += stage.crew
                    qualified = [slot for slot in free if slot in self.roster.offers
                                 and self.roster.offers[slot].tools.issuperset(recipe.tools)]
                    needed.update(qualified[:places])
        for slot in self.waiting.intersection(needed):
            self.people.wake(self.members[slot], tick)

    def plan_crew(self, workers, stored, elapsed):
        """Serve ongoing demand plus one season of catch-up, limited by loads in reach."""
        world, content = self.world, self.content
        available = self.farm.plan(world.tick, [slot for slot in workers if slot != self.parent], elapsed)
        self.builder = self.farm.builder if world.built else next(iter(available), None)
        if not world.built:
            available = []
        center = world.home or (self.people.slots[workers[0]].pos if workers else None)
        self.nodes = self.stocked = self.units = 0
        if center:
            for node in world.nearby(center, (content.staple,)):
                qty = world.available(node)
                self.nodes += 1
                self.stocked += qty > 0
                self.units += qty
        yield_per_season = self.flow.production * content.season / content.day
        shortage = self.target - stored - self.farm.pipeline - self.farm.waiting
        shortage -= self.crop_share(shortage)
        demand = max(0, self.budget + self.growth + shortage - self.flow.harvest)
        self.demand = ceil(demand / yield_per_season) if yield_per_season else int(bool(demand))
        self.batch = max(stored, self.budget) if len(self.members) > 1 else float('inf')
        unit = content.staple
        units_per_trip = min(content.free_load / content.weight[unit], self.batch / content.food[unit])
        loads = int(self.units / units_per_trip)
        self.capacity = max(1, min(self.stocked, loads))
        wild = self.labor.supplement(min(self.demand, self.capacity, len(available)))
        self.crew = set(available[:wild])
        self.idle = len(available) - len(self.crew)

    def crop_share(self, gap):
        """Only the home pantry receives wild supplements. Other kitchens draw on the crop."""
        return max(0, gap) * self.flow.annex_draw / self.budget

    def meal_share(self, value):
        content = self.content
        demand = content.meal + content.rest * content.period * content.activity
        return min((name for name, share in content.rations.items() if value * share >= demand),
                   key=content.rations.get, default='full')

    def forecast(self, tick):
        """Reprice the current mouths immediately, before the next meal arrives."""
        content, flow = self.content, self.flow
        flow.measure(tick - 1, (tick - self.last_plan) * self.rate)
        self.budget = max(flow.consumed, self.rate * content.season * flow.meal_cost)
        self.net = flow.delivered - flow.consumed
        self.newborn = content.consumption(0) * content.season * flow.meal_cost
        self.growth = self.added_rate * content.season * flow.meal_cost
        self.reserve = self.budget * self.buffers.horizon / content.season
        self.upkeep = self.buffers.price(self.budget, self.farm.lines)
        self.need = self.growth + self.upkeep + (self.budget - flow.consumed)
        self.target = self.reserve + content.birth

    def assignment(self, person, job, why, steps):
        self.obs.decision(self.world.tick, person, job, why)
        return steps

    def ingredient(self, pack, project, copies=1):
        tools = [(tool, 1) for tool in project.tools]
        materials = [(item, copies * amount) for item, amount in project.inputs]
        for item, amount in tools + materials:
            missing = amount - pack.count[item]
            if missing > 0:
                if item in self.content.habitat:
                    return item, missing
                return self.ingredient(pack, self.content.recipes[item][0])
        return project

    def source(self, person, items, urgent=False, shift=None, circuit=False, depot=None, radius=HORIZON,
               materials=None):
        world, content = self.world, self.content
        center = world.home or person.pos
        candidates = []
        for node in world.nearby(center, items, radius):
            if node.ident in world.claimed:
                continue
            qty = world.available(node)
            if not qty:
                continue
            steps = max(0, distance(node.pos, person.pos) - FORAGE_REACH)
            if node.item in content.food:
                age = content.period if urgent else content.year
                value = content.worth(node.item, age)
                if not value:
                    continue
                cost = content.steps.get(world.tiles.get(node.pos), min(content.steps.values()))
                effort = steps * cost + qty * content.costs['forage']['stamina']
                back = distance(node.pos, center)
                if depot:
                    back = distance(node.pos, depot) + distance(depot, center)
                    travel = (steps + back) * content.walk_ticks * content.drain
                    meals = ceil((travel + (effort + back * cost) * content.activity) / content.meal)
                    if qty <= meals:
                        continue
                charge = content.energy if person.pos == center else person.energy
                if circuit and effort + back * cost > charge:
                    continue
                if shift:
                    deadline, reserve, _ = shift
                    rest = max(0, effort + back * cost + reserve - person.energy) / content.rest
                    if world.tick + rest + (steps + back) * content.walk_ticks + qty > deadline:
                        continue
                score = value * qty / effort
            else:
                score = 1 / (1 + steps)
            candidates.append((score, -node.ident, node))
        for _, _, node in sorted(candidates, reverse=True):
            if not world.built or node.item not in content.food:
                if materials is not None and world.built:
                    trip = trips.forage(person, node, min(materials, world.available(node)))
                    if not trip or not trip.funded(world) or not self.roster.allows(person, trip):
                        continue
                return node
            qty = min(world.available(node), int((content.carry - person.pack.load()) / content.weight[node.item]))
            trip = trips.forage(person, node, qty, depot)
            if not trip or qty <= 0:
                continue
            if shift and shift[2]:
                harvest, field, kitchen = shift
                offset = world.calendar_offset
                close = ((harvest + offset) // content.season + 1) * content.season - offset
                recovery = content.rest * content.recovery(person.age(world.tick), person.food)
                if trip.ready(field + kitchen, recovery) > close:
                    continue
            approach = (trip.back - world.tick) - trip.delivery
            if person.pos != world.home and world.granary.food(world.tick) >= content.meal:
                survival = person.food + person.pack.food(world.tick + approach)
                if survival <= approach * content.consumption(person.age(world.tick)) + content.meal:
                    continue
            load = person.pack.food(trip.back) + qty * content.worth(node.item, trip.delivery)
            if load >= trip.debit and self.roster.allows(person, trip):
                return node

    def scout(self, person, item):
        world = self.world
        target = world.frontier(person.pos, self.content.habitat[item])
        if target is None:
            return self.assignment(person, 'idle', 'no frontier', jobs.wait(self.next_plan))
        if world.built:
            trip = trips.quote(person, target)
            if trip.food < 0 or not self.roster.allows(person, trip):
                return self.stage(person, trip)
            self.roster.commit(person, trip)
        return self.assignment(person, 'scout', f'find {self.content.names[item]} toward {target}',
                               jobs.walk(world, person, target))

    def harvest(self, person, node, count, reason):
        if self.world.built:
            trip = trips.forage(person, node, count)
            if trip:
                if (trip.material and not trip.funded(self.world)) or not self.roster.allows(person, trip):
                    return self.stage(person, trip)
                self.roster.commit(person, trip)
        why = f'{reason}; {count} {self.content.names[node.item]} at {node.pos}'
        return self.assignment(person, 'gather', why, jobs.gather(self.world, person, node, count))

    def stage(self, person, trip):
        why = f'back={trip.back} debit={trip.debit:.0f} keep kitchen covered'
        if person.pos != self.world.home:
            return self.assignment(person, 'deposit', why, jobs.deposit(self.world, person))
        return self.assignment(person, 'stage', why, jobs.standby(self.world, person, self.next_plan))

    def parent_trip(self, person, stored):
        world, content = self.world, self.content
        site = world.approach(world.home, world.stone, content.birth_range)
        if site == world.home:
            return True
        charge = 2 * distance(world.home, site) * world.stride_cost
        trip = trips.quote(person, site, charge=charge, outbound=content.carry)
        if stored < content.birth + trip.debit or not self.roster.allows(person, trip, birth=True):
            return False
        self.roster.commit(person, trip)
        return True

    def fetch(self, person, item, count, reason):
        node = self.source(person, {item}, materials=count)
        if node:
            return self.harvest(person, node, min(count, self.world.available(node)), reason)
        if self.world.built and any(self.world.available(node) for node in self.world.nearby(self.world.home, (item,))
                                    if node.ident not in self.world.claimed):
            if person.pos != self.world.home:
                return self.assignment(person, 'deposit', 'no funded material route', jobs.deposit(self.world, person))
            return self.assignment(person, 'stage', 'no funded material route',
                                   jobs.standby(self.world, person, self.next_plan))
        return self.scout(person, item)

    def assign(self, person):
        world, content = self.world, self.content
        tick = world.tick
        pack = person.pack
        pack.expire(tick)
        if person in self.arrivals:
            return self.assignment(person, 'unload', 'opening stock, not local output', self.unload(person))
        if self.expedition and person in self.expedition.party:
            return self.expedition.prepare(person)
        if not person.worker(tick):
            return self.assignment(person, 'home', 'dependent eats at pantry', jobs.dependent(world, person))
        if (world.built and person.pos == world.home and self.checked != tick and self.parent is None
                and (not self.farm.offer_ticks or self.roster.relief(person.slot))):
            self.forecast(tick)
            stored = world.granary.food(tick)
            convertible = self.farm.convertible()
            why = (f'store={stored:.0f} convertible={convertible} ready={self.buffers.ready:.0f} '
                   f'reserve={self.reserve:.0f} offer={content.birth} '
                   f'delivery={self.flow.delivered:.0f} meals={self.flow.consumed:.0f} '
                   f'budget={self.budget:.0f} net={self.net:.0f} need={self.need:.0f} '
                   f'newborn={self.newborn:.0f} margin={self.growth - self.newborn:.0f} upkeep={self.upkeep:.0f} '
                   f'firm={self.farm.firm} land={self.farm.land} support={self.farm.support} '
                   f'seed_need={self.farm.seed_need} bridge={self.farm.bridge} '
                   f'after_birth={self.labor.after_birth:.0f} '
                   f'parent_busy={int(self.parent is not None)}')
            if (stored + convertible >= self.target
                    and stored >= self.buffers.ready + content.birth and self.net >= self.need
                    and self.labor.after_birth >= 0 and self.parent_trip(person, stored)):
                return self.assignment(person, 'raise', why, jobs.raise_child(self, person))
            self.obs.decision(tick, person, 'no-raise', why)
            self.checked = tick
        if world.built and self.order != self.ration:
            self.ration = self.order
            return self.assignment(person, 'ration', f'{self.order} matches unit worth',
                                   jobs.ration(self.order, world.home, content.reach))
        carried = pack.food(tick, content.meal)
        short = carried + person.food < content.full
        if not world.built:
            return self.construct(person, short)
        if pack.count[content.crop.item] and world.granary.destination(pack.count[content.crop.item]):
            return self.assignment(person, 'deposit', 'finish crop delivery', jobs.deposit(world, person))
        if person.pos == world.home and person.slot not in self.farm.assignments and person.slot != self.farm.builder:
            task = self.farm.kitchen(person)
            if task:
                return task
        if person.slot in self.crew:
            return self.provision(person, carried, short)
        if person.slot == self.farm.builder:
            if short and distance(person.pos, world.home) > content.reach:
                node = self.source(person, content.wild, urgent=True, circuit=self.flow.baked > 0)
                if node:
                    return self.harvest(person, node, world.available(node), 'provision construction')
                if self.flow.baked:
                    return self.assignment(person, 'deposit', 'recharge at the pantry', jobs.deposit(world, person))
            task = self.farm.construct(person)
            if task:
                return task
        if pack.food(tick) or person.pos != world.home:
            return self.assignment(person, 'deposit', 'shift over', jobs.deposit(world, person))
        stage = self.farm.assignments.get(person.slot)
        if stage:
            task = self.farm.assign(person, stage)
            if task:
                return task
        if self.expedition:
            task = self.expedition.supply(person)
            if task:
                return task
        deadline = self.next_plan if pack.count[content.crop.item] else None
        return self.assignment(person, 'idle', 'crew at capacity', jobs.standby(world, person, deadline))

    def unload(self, person):
        for item in (self.content.crop.item, self.content.staple):
            if person.pack.count[item]:
                yield 'store', self.content.names[item]
        self.arrivals.remove(person)
        self.next_plan = self.world.tick + 1

    def construct(self, person, short):
        world, content = self.world, self.content
        if short:
            node = self.source(person, content.wild, urgent=True)
            if node:
                return self.harvest(person, node, world.available(node), 'provision construction')
        need = self.ingredient(person.pack, content.storage)
        if need is content.storage:
            if not world.home:
                for item in (content.crop.item, content.staple):
                    if not any(world.nearby(person.pos, (item,), SIGHT)):
                        return self.scout(person, item)
                world.home, stone = world.site(person.pos)
                if not world.home:
                    return self.scout(person, content.crop.item)
            else:
                stone = world.stone
            field_share = self.meal_share(content.worth(content.staple, content.year))
            return self.assignment(person, 'settle', f'pantry at {world.home}; field ration={field_share}',
                                   jobs.settle(world, person, stone, field_share))
        if isinstance(need, Project):
            return self.assignment(person, 'craft', f'storage needs {need.name}', jobs.craft(world, person, need))
        return self.fetch(person, *need, 'build input')

    def provision(self, person, carried, short):
        world, content = self.world, self.content
        stored = world.granary.food(world.tick)
        if person.pos != world.home and not carried and stored >= content.meal and person.food < content.hungry:
            return self.assignment(person, 'return', 'hungry away from pantry', jobs.walk(world, person, world.home))
        urgent = stored < self.reserve and short
        supplement = self.flow.baked > 0
        shift = self.farm.shifts.get(person.slot) if stored or supplement else None
        launch = not supplement and person.pos == world.home and person.slot in self.farm.essential
        radius = world.radius if launch else HORIZON
        node = self.source(person, {content.staple}, shift=shift, circuit=supplement, radius=radius)
        if (shift or supplement or launch) and not node:
            why = f'field shift at {shift[0]} needs {shift[1]} stamina' if shift else 'no local supplement'
            if carried or person.pos != world.home:
                return self.assignment(person, 'deposit', why, jobs.deposit(world, person))
            return self.assignment(person, 'stage', why, jobs.standby(world, person, self.next_plan))
        if not node and urgent:
            node = self.source(person, content.wild, True)
        if node and distance(person.pos, node.pos) > HORIZON:
            return self.assignment(person, 'deposit', 'cross district via pantry', jobs.deposit(world, person))
        if carried and (not node or person.pack.load() >= content.free_load
                        or person.pack.food(world.tick) >= self.batch):
            why = f'store={stored:.0f} batch={self.batch:.0f} load={person.pack.load():.1f}'
            return self.assignment(person, 'deposit', why, jobs.deposit(world, person))
        opening = stored < content.meal and person.pos == world.home and person.food > content.hungry
        if opening or (urgent and not node):
            shore = next((tile for tile in square(world.home, content.shore)
                          if world.tiles.get(tile) in content.water), None)
            if shore:
                return self.assignment(person, 'fish', 'supply a meal from the shore', jobs.fish(world, person, world.home))
        if node:
            return self.harvest(person, node, world.available(node), f'stock {self.stock:.0f}/{self.target:.0f}')
        if distance(person.pos, world.home) >= HORIZON:
            return self.assignment(person, 'return', 'search radius reached', jobs.walk(world, person, world.home))
        return self.scout(person, content.staple)
