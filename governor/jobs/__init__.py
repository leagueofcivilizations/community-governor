"""Jobs yield a command or a wake tick. Replies resume the same job."""

from math import ceil

from governor.content import ADULT, FORAGE_REACH
from governor.world import HORIZON, distance


REFUEL_SHARE = 0.5


def rest(world, person, target):
    if person.rate == world.content.idle:
        result = yield 'rest', ''
        if not result['ok'] and result.get('reason') != 'already_resting':
            yield world.tick + world.content.period
            return
    wait = ceil((target - person.energy) / person.recovery())
    yield world.tick + max(1, wait)


def charge(world, person, cost):
    if person.energy < cost:
        yield from rest(world, person, cost)


def walk(world, person, target):
    start = world.tick
    try:
        return (yield from travel(world, person, target))
    finally:
        world.travel_ticks += world.tick - start


def travel(world, person, target):
    if target is None or target in world.blocked:
        return False
    origin = person.pos
    spent = walking = 0
    while person.pos != target:
        start, energy = world.tick, person.energy
        person.destination = target
        result = yield 'goto', '%d,%d' % target
        person.destination = None
        if result.get('data', {}).get('path_tiles'):
            yield 'rest', ''
            return False
        walking += world.tick - start
        spent += max(0, energy - person.energy)
        if result.get('reason') == 'no_stamina':
            yield from rest(world, person, world.content.period * world.content.rest)
        elif result.get('reason') == 'interrupted':
            continue
        elif not result['ok']:
            if target != world.home and result.get('reason') not in ('too_far', 'no_path', 'superseded'):
                world.blocked.add(target)
            return False
    if walking:
        key = (origin, target)
        cost, ticks = world.crossings.get(key, (0, 0))
        world.crossings[key] = max(spent, cost), max(walking, ticks)
    return True


def gather(world, person, node, count):
    content = world.content
    world.claimed.add(node.ident)
    try:
        target = world.approach(person.pos, node.pos)
        cost = content.costs['forage']['stamina']
        if target and world.built and person.pos == world.home:
            steps = distance(person.pos, target)
            stride = max(world.stride_cost, content.steps[world.tiles[target]])
            circuit = 2 * steps * stride + count * cost
            yield from charge(world, person, min(content.energy, circuit))
        if not (yield from walk(world, person, target)):
            if not target or target in world.blocked:
                world.nodes[node.ident].qty = 0
            return
        count = min(count, int((content.carry - person.pack.load()) / content.weight[node.item]))
        if count <= 0:
            return
        yield from charge(world, person, min(content.energy, cost * count))
        result = yield 'forage', f'{content.names[node.item]} {count}'
        current = world.nodes[node.ident]
        work = result.get('data', {}).get('work', {})
        if current.seen < world.tick and work.get('done'):
            current.qty = max(0, current.qty - work['done'])
        stopped = work.get('stopped', result.get('reason'))
        if stopped in ('no_resource', 'depleted'):
            for other in world.nearby(person.pos, (node.item,), FORAGE_REACH):
                other.qty = 0
        elif stopped == 'no_stamina':
            yield from rest(world, person, content.energy * REFUEL_SHARE)
    finally:
        world.claimed.discard(node.ident)


def fish(world, person, target):
    if not (yield from walk(world, person, target)):
        return
    cost = world.content.costs['fish']
    casts = world.content.period // cost['cooldown_ticks']
    yield from charge(world, person, cost['stamina'] * casts)
    result = yield 'fish', str(casts)
    reason = result.get('reason')
    if reason == 'storm':
        yield (world.tick // world.content.weather_period + 1) * world.content.weather_period
    elif reason == 'cooldown':
        yield world.tick + result['data']['ready_in_ticks']
    elif person.pack.food(world.tick):
        yield from deposit(world, person)


def craft(world, person, project):
    yield from charge(world, person, project.cost)
    result = yield 'craft', project.name
    return result['ok']


def build(world, person, project, site=None):
    if (yield from walk(world, person, site or world.home)):
        yield from charge(world, person, project.cost)
        result = yield 'build', project.name
        return result['ok'] or result.get('reason') == 'already_complete'


def settle(world, person, stone, field_share):
    if world.stone is None:
        if not (yield from walk(world, person, stone)):
            world.home = None
            return
        yield from charge(world, person, world.content.costs['plant']['stamina'])
        result = yield 'plant', world.content.names[world.content.stone]
        if not result['ok']:
            world.home = None
            reason = result.get('reason')
            if reason in ('too_close', 'occupied', 'wrong_terrain', 'invalid_tile'):
                world.rejected_stones.add(stone)
            if reason == 'too_close':
                target = world.frontier(person.pos, world.content.crop.terrain)
                if target:
                    yield from walk(world, person, target)
                else:
                    yield world.tick + world.content.period
            return
        world.stone = stone
        world.blocked.add(stone)
    if (yield from walk(world, person, world.home)):
        project = world.content.storage
        yield from charge(world, person, project.cost)
        result = yield 'build', project.name
        world.built = result['ok']
        if world.built and field_share != 'full':
            yield from field_rations(world, field_share)


def deposit(world, person):
    if not (yield from walk(world, person, world.home)):
        return
    for item in list(person.pack.count):
        qty = person.pack.count[item]
        if qty and (item in world.content.food or item == world.content.crop.item):
            granary = world.granary
            crop = item == granary.item
            pos = granary.destination(qty) if crop else None
            if crop and pos is None:
                continue
            target = ' @%d,%d' % pos if pos else ''
            if crop:
                granary.incoming[pos] += qty
            try:
                result = yield 'store', f'{world.content.names[item]} {qty}{target}'
            finally:
                if crop:
                    granary.incoming[pos] -= qty
            if result.get('reason') == 'no_item':
                person.pack.take(item, qty, world.tick)
            elif not result['ok']:
                yield world.tick + world.content.period


def standby(world, person, until=None):
    if person.rate == world.content.idle and person.energy < world.content.energy:
        dispatch = person.town.next_plan
        yield 'rest', ''
        if until is None and world.tick >= dispatch:
            until = dispatch
    person.standby = True
    if until is None:
        person.town.waiting.add(person.slot)
    try:
        yield until
    finally:
        if until is None:
            person.town.waiting.discard(person.slot)
        person.standby = False


def raise_child(town, person):
    world = town.world
    content = world.content
    town.parent = person.slot
    try:
        site = world.approach(world.home, world.stone, content.birth_range)
        steps = distance(world.home, site)
        walk_ticks = ceil(steps * content.loaded_ticks)
        offer = content.birth
        if steps:
            yield from charge(world, person, min(content.energy, 2 * steps * world.stride_cost))
            travel = walk_ticks * content.drain + steps * world.stride_cost * content.activity
            offer += 2 * travel + max(content.meal, world.granary.best(world.tick)[0])
        price = 1
        while True:
            estimate = person.pack.food(world.tick + walk_ticks)
            short = offer - estimate * price
            if short <= 0:
                if steps and not (yield from walk(world, person, site)):
                    return
                result = yield 'raise', ''
                if steps:
                    yield from deposit(world, person)
                    return
                if result.get('reason') == 'population_cap':
                    yield from deposit(world, person)
                    yield town.next_plan
                    return
                if result.get('reason') != 'not_enough_food':
                    return
                have = result['data']['have']
                price = have / estimate
                short = content.birth - have
            value, item, chest = world.granary.best(world.tick + walk_ticks)
            if not value or not price:
                return
            room = int((content.carry - person.pack.load()) / content.weight[item])
            count = min(world.granary.kitchens[chest].count[item], ceil(short / (value * price)))
            if count > room:
                yield from deposit(world, person)
                yield town.next_plan
                return
            target = ' @%d,%d' % chest if chest else ''
            result = yield 'retrieve', f'{content.names[item]} {count}{target}'
            if not result['ok']:
                yield town.next_plan
                return
    finally:
        town.parent = None


def dependent(world, person):
    if world.home and distance(person.pos, world.home) > world.content.reach:
        yield from walk(world, person, world.home)
    yield max(person.born + ADULT * world.content.year, world.tick + world.content.year)


def wait(tick):
    yield tick


def ration(level, home, radius):
    yield 'ration', f'{level} @%d,%d {radius}' % home


def field_rations(world, level):
    """Four squares cover the district except the pantry: full removes an order."""
    east, north = world.home
    offset = HORIZON + world.content.reach + 1
    for center in ((east - offset, north), (east + offset, north),
                   (east, north - offset), (east, north + offset)):
        yield from ration(level, center, HORIZON)
