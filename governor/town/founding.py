"""One shipment: assemble the building kits, fill a wayside store, then walk."""

from math import ceil, inf

from governor import jobs
from governor.content import ADULT, RETIRE, SIGHT
from governor.jobs.fields import withdraw
from governor.world import Coverage, distance, square
from . import trips


STORES = 2


def blocked(town):
    farm = town.farm
    return (town.parent is None and town.net < town.need and
            ((farm.sow.remaining > 0 and town.world.farmland() is None) or
             (farm.saturated and town.world.tick < farm.spring_end)))


def volunteers(town):
    """Longest remaining service first, with a childhood still to give."""
    tick = town.world.tick
    for born, slot in reversed(town.roster.births):
        if born + RETIRE * town.content.year <= tick + ADULT * town.content.year:
            break
        person = town.members[slot]
        if (person.worker(tick) and person.standby and person.pos == town.world.home
                and slot not in town.farm.assignments and slot not in town.crew and slot != town.builder
                and person not in town.arrivals):
            yield person


def reinforce(town, towns):
    """Each daughter has at most one open shipment with its mother."""
    if (not town.world.cache_pos or town.parent is not None or town.lineage.due < inf
            or town.lineage.minimum <= town.lineage.required):
        return
    requests = [other.lineage for other in towns if other.lineage.mother is town
                and not other.lineage.incoming and other.lineage.due < inf]
    for request in sorted(requests, key=lambda order: order.due):
        for person in volunteers(town):
            if not town.roster.offers[person.slot].tools.issuperset(request.tools):
                continue
            if not town.lineage.can_spare(person):
                continue
            voyage = outfit(town, {person: None}, towns, request.town)
            if voyage:
                request.incoming = voyage
                town.roster.cover(person.slot, None, None)
                return voyage


def commission(town, towns):
    if not blocked(town) or town.world.tick < town.next_commission:
        return
    content = town.content
    stations = list(dict.fromkeys(station for _, recipe in content.chain for station in recipe.stations))
    builders = [content.storage, *stations]
    hands = list(volunteers(town))
    print(f'founding_bid t={town.world.tick} town={town.obs.number} volunteers={len(hands)} '
          f'porters={sum(not person.pack.load() for person in hands)} kits={len(builders)} '
          f'qualified={sum(bool(town.roster.offers[person.slot].tools) for person in hands)} '
          f'shifts={town.labor.left // content.period} balance={town.labor.balance:.0f}', flush=True)
    party = {}
    for tool in sorted(town.farm.tools):
        trained = next((person for person in hands if person.pack.count[tool]), None)
        if not trained:
            return
        party[trained] = None
        hands.remove(trained)
    porters = [person for person in hands if not person.pack.load()]
    if len(porters) < len(builders):
        return
    party.update(zip(porters, builders))
    return outfit(town, party, towns)


def outfit(town, party, towns, destination=None):
    world, farm, content = town.world, town.farm, town.content
    tick = world.tick
    firm = int((town.labor.annual - len(party) * content.year) / town.labor.price_per_seed)
    if firm < farm.bridge or not farm.planted:
        return
    crop = content.crop
    surplus = max(1, farm.ripe / farm.planted - 1)
    annual = content.drain * content.year * town.flow.meal_cost
    seeds = ceil(len(party) * annual / (surplus * town.buffers.value[crop.item]))
    if not destination:
        seeds = max(crop.seeds, seeds)
    if world.granary.extra < seeds + farm.bank:
        return
    districts = [other.world for other in towns]
    if destination:
        site = destination.world.home
    else:
        site = world.settlement(districts, ceil(seeds / crop.seeds), content.reach)
        town.next_commission = farm.spring_end
        if not site:
            return
    steps = distance(world.home, site)
    walk = ceil(steps * content.loaded_ticks)
    food = content.staple
    worth = content.worth(food, walk + content.year)
    share = content.rations[town.meal_share(worth)]
    meals = ceil((content.year + walk) / content.period)
    units = ceil(max(meals * share, (annual + walk * content.drain) / worth))
    loads = {}
    remaining = seeds
    for person, project in party.items():
        kit = sum(content.weight[item] * count for item, count in project.inputs) if project else 0
        room = content.carry - person.pack.load() - kit - units * content.weight[food]
        if project is content.storage:
            tools = {tool for item, _ in project.inputs for tool in content.recipes[item][0].tools}
            room -= (STORES - 1) * kit + sum(content.weight[tool] for tool in tools)
        loads[person] = min(remaining, int(room / content.weight[crop.item]))
        remaining -= loads[person]
    if remaining or min(loads.values()) < 0 or not town.labor.commission(len(party)):
        return
    voyage = Expedition(town, site, party, loads, units, walk, destination)
    retire = [person.born + RETIRE * content.year for person in party]
    if destination:
        settler = next(iter(party))
        print(f'settler t={tick} town={town.obs.number} to={destination.obs.number} '
              f'due={destination.lineage.due} minimum_left={town.lineage.minimum - 1} '
              f'required={town.lineage.required} id={settler.ident} retire={retire} '
              f'seeds={seeds} food={units}', flush=True)
        return voyage
    world.centers.update(district.home for district in districts)
    world.centers.add(site)
    reason = 'no_kitchen_site' if farm.saturated else 'no_field_site'
    print(f'commission t={tick} year={tick/content.year:.4f} town={town.obs.number} '
          f'why=net_below_need_and_{reason} net={town.net:.2f} need={town.need:.2f} '
          f'fields={len(world.fields)} unplaced={farm.sow.remaining} free=0 '
          f'after_departure={firm} bridge={farm.bridge} '
          f'site={site} distance={steps} radius={world.radius} party={len(party)} '
          f'walk_ticks={walk} annual_per_adult={annual:.0f} seeds={seeds} food={units * len(party)} '
          f'retire={retire}', flush=True)
    return voyage


class Expedition:
    def __init__(self, town, site, party, loads, units, walk, destination=None):
        self.town = town
        self.world = town.world
        self.site = site
        self.destination = destination
        self.party = party
        self.loads = loads
        self.units = units
        self.order = (units + 1) * len(party)
        self.walk = walk
        self.incoming = 0
        self.reserved = 0
        self.opening = self.world.cache.count[town.content.staple]
        self.receipts = self.withdrawals = self.meals = self.expired = 0
        self.ready = set()
        self.arrived = set()
        self.departing = False
        self.carried = 0

    def supply(self, person):
        """Pull from the pantry first. Only the uncovered order goes to production."""
        world, town = self.world, self.town
        food = town.content.staple
        short = self.order - world.cache.count[food] - self.incoming
        if self.departing or not world.cache_pos or short <= 0:
            return
        available = world.store.count[food] - self.reserved
        if available > 0:
            capacity = int((town.content.carry - person.pack.load()) / town.content.weight[food])
            amount = min(short, available, capacity)
            if amount:
                charge = 2 * world.stride_cost * distance(world.home, world.cache_pos)
                trip = trips.quote(person, world.cache_pos, charge=charge, outbound=amount * town.content.weight[food])
                if (town.content.worth(food, trip.delivery) * amount < trip.debit
                        or not town.roster.allows(person, trip)):
                    return
                town.roster.commit(person, trip)
                return town.assignment(person, 'outfit', f'pull {amount} of {short} from pantry to {world.cache_pos}',
                                       self.haul(person, amount))
            return
        node = town.source(person, {food}, circuit=True, depot=world.cache_pos)
        if node:
            amount = world.available(node)
            town.roster.commit(person, trips.forage(person, node, amount, world.cache_pos))
            return town.assignment(person, 'resupply', f'pantry short {short}; patch {amount} at {node.pos}',
                                   self.haul(person, amount, node))

    def haul(self, person, amount, node=None):
        """Route new output straight to the requested store, before automatic meals."""
        world = self.world
        food = world.content.staple
        name = world.content.names[food]
        self.incoming += amount
        try:
            if node:
                yield from jobs.gather(world, person, node, amount)
            else:
                self.reserved += amount
                try:
                    yield from jobs.charge(world, person, 2 * world.stride_cost * distance(world.home, world.cache_pos))
                    yield 'retrieve', f'{name} {amount}'
                finally:
                    self.reserved -= amount
                self.withdrawals += person.pack.count[food]
            if person.pack.count[food] and (yield from jobs.walk(world, person, world.cache_pos)):
                qty = person.pack.count[food]
                if qty:
                    yield 'store', f'{name} {qty}'
        finally:
            self.incoming -= amount
        yield from jobs.walk(world, person, world.home)

    def prepare(self, person):
        town, world = self.town, self.world
        content = town.content
        project = self.party[person]
        if person.pos != world.home:
            return town.assignment(person, 'muster', 'assemble kit and recharge at pantry',
                                   jobs.walk(world, person, world.home))
        if project:
            copies = STORES if project is content.storage and world.cache_pos else 1
            need = town.ingredient(person.pack, project, copies)
            if isinstance(need, tuple):
                return town.fetch(person, *need, f'kit for {project.name} at {self.site}')
            if need is not project:
                return town.assignment(person, 'craft', f'kit needs {need.name}', jobs.craft(world, person, need))
            if project is content.storage and not world.cache_pos:
                pos = self.cache_site()
                return town.assignment(person, 'cache', 'stage outside pantry meal reach', self.build_cache(person, pos))
        if world.cache_pos:
            steps = distance(world.home, world.cache_pos) + distance(world.cache_pos, self.site)
            building = copies * project.cost if project else 0
            charge = min(content.energy, steps * world.stride_cost + building)
            if person.energy < charge:
                return town.assignment(person, 'muster', f'{charge} stamina for walk and build',
                                       jobs.charge(world, person, charge))
            self.ready.add(person)
        if len(self.ready) == len(self.party) and not self.departing:
            phase = world.tick % content.year
            harvest = (content.crop.harvest[0] - phase) % content.year
            spring = (phase + self.walk) % content.year
            room = content.crop.sow[1] - content.period
            self.departing = (self.walk < harvest and (phase >= content.crop.harvest[1] or spring < room)
                              and (not self.destination or town.lineage.due == inf)
                              and world.cache.count[content.staple] >= self.order
                              and world.granary.extra >= sum(self.loads.values()) + town.farm.bank)
            if self.departing:
                print(f'depart t={world.tick} year={world.tick/content.year:.4f} town={town.obs.number} '
                      f'site={self.site} order={self.order} opening={self.opening} withdrawn={self.withdrawals} '
                      f'received={self.receipts} meals={self.meals} expired={self.expired} '
                      f'cache={world.cache.count[content.staple]}',
                      flush=True)
                for settler in self.party:
                    if settler.standby:
                        town.people.wake(settler, world.tick)
        if self.departing and person not in self.arrived:
            return town.assignment(person, 'depart', f'load for {self.site}', self.travel(person, project))
        return town.assignment(person, 'muster', f'kits={len(self.ready)} cache={world.cache.count[content.staple]}/{self.order}',
                               jobs.standby(world, person, town.next_plan))

    def cache_site(self):
        """Avoid feeding passing crews on shortest paths between fields and home."""
        world = self.world
        clearance = 2 * world.content.reach

        plots = [(plot, distance(world.home, plot) + clearance) for plot in world.plots]
        rings = {}
        for steps in range(clearance + 1, SIGHT + 1):
            ring = rings[steps] = Coverage(world.home, steps)
            for plot, limit in plots:
                if limit >= steps:
                    ring.add(plot, limit - steps)
            ring.count()
        sites = ((tile, distance(world.home, tile)) for tile in square(world.home, SIGHT)
                 if tile not in world.blocked and world.tiles.get(tile) in world.content.land)
        return min((rings[steps][tile], steps, tile[1], tile) for tile, steps in sites if steps in rings)[-1]

    def build_cache(self, person, pos):
        if (yield from jobs.build(self.world, person, self.world.content.storage, pos)):
            self.world.cache_pos = pos

    def abandon(self, reason):
        town = self.town
        if town.expedition is not self:
            return
        town.expedition = None
        if self.destination:
            self.destination.lineage.incoming = None
        else:
            self.world.centers.discard(self.site)
        town.next_plan = self.world.tick + 1
        for settler in self.party:
            if settler.standby:
                town.people.wake(settler, town.next_plan)
        town.obs.alarm(self.world.tick, f'expedition abandoned site={self.site}: {reason}')

    def travel(self, person, project):
        """Finish any outstanding command, but issue no more after a party failure."""
        journey = self.deliver(person, project)
        reply = None
        try:
            while self.town.expedition is self:
                try:
                    command = journey.send(reply)
                except StopIteration:
                    return
                reply = yield command
        finally:
            journey.close()
            person.destination = None

    def deliver(self, person, project):
        world, content = self.world, self.town.content
        seeds = self.loads[person]
        while person.pack.count[content.crop.item] < seeds:
            available, pos = world.granary.source()
            if not available:
                return self.abandon('seed short at departure')
            result = yield from withdraw(world, pos, min(available, seeds - person.pack.count[content.crop.item]))
            if not result['ok']:
                return self.abandon('could not withdraw seed')
        yield from jobs.walk(world, person, world.cache_pos)
        food = content.staple
        while person.pack.count[food] < self.units:
            qty = self.units - person.pack.count[food]
            result = yield 'retrieve', f'{content.names[food]} {qty}'
            if not result['ok']:
                return self.abandon('cache short at departure')
        self.carried += person.pack.food(world.tick)
        self.town.obs.decision(world.tick, person, 'walk', f'{seeds} seeds and {self.units} provisions to {self.site}')
        if not (yield from jobs.walk(world, person, self.site)):
            return self.abandon('unreachable settlement')
        if project and not (yield from jobs.build(world, person, project, self.site)):
            return self.abandon(f'could not build {project.name}')
        if project is content.storage:
            self.annex = world.annex(self.site)
            if not self.annex or not (yield from jobs.build(world, person, project, self.annex)):
                return self.abandon('could not build annex')
            yield from jobs.walk(world, person, self.site)
            yield from jobs.field_rations(world, 'full')
        self.arrived.add(person)
        while self.town.expedition is self:
            yield from jobs.standby(world, person, self.town.next_plan)
