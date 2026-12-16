"""One plot at a time. Cut even with a full pack: only standing crop expires."""

from . import charge, deposit, walk
from governor.world import distance


def withdraw(world, pos, amount):
    granary = world.granary
    target = ' @%d,%d' % pos if pos else ''
    granary.outgoing[pos] += amount
    try:
        return (yield 'retrieve', f'{world.content.names[granary.item]} {amount}{target}')
    finally:
        granary.outgoing[pos] -= amount


def approach(world, person, plot):
    """The route to a crop can cross costlier terrain than the plot itself."""
    energy = person.energy
    arrived = yield from walk(world, person, plot.pos)
    if arrived:
        plot.approach_cost = max(plot.approach_cost, energy - person.energy)
    return arrived


def sow(world, person, plot, seeds, deadline):
    content = world.content
    item = content.crop.item
    if not (yield from walk(world, person, world.home)):
        return
    if world.tick >= deadline:
        return
    name = content.names[item]
    available, pos = world.granary.source()
    result = yield from withdraw(world, pos if available >= seeds else None, seeds)
    if not result['ok']:
        return
    arrived = yield from approach(world, person, plot)
    planted = 0
    while arrived and world.tick < deadline:
        yield from charge(world, person, content.costs['plant']['stamina'])
        if world.tick >= deadline:
            break
        result = yield 'plant', f'{name} {person.pack.count[item]}'
        if result.get('reason') == 'no_stamina':
            continue
        if result['ok']:
            planted = result['data']['seeds']
            plot.capacity = result['data']['capacity']
            plot.standing = planted
            plot.renew = world.tick + content.tending
        elif result['reason'] == 'occupied':
            world.occupied.add(plot.pos)
        break
    yield from deposit(world, person)
    return planted


def tend(world, person, plot):
    if not (yield from walk(world, person, plot.pos)):
        return
    result = yield 'tend', ''
    if result['ok']:
        plot.renew = world.tick + world.content.tending
    yield from walk(world, person, world.home)
    return int(result['ok'])


def reap(world, person, plot, deadline):
    if not (yield from approach(world, person, plot)):
        return
    cut = 0
    back = max(plot.approach_cost, distance(world.home, plot.pos) * world.stride_cost)
    cost = world.content.costs['reap']['stamina']
    while plot.standing and world.tick < deadline:
        if cut and person.food < world.content.hungry and person.energy < back + cost:
            break
        yield from charge(world, person, cost)
        if world.tick >= deadline:
            break
        result = yield 'reap', ''
        if not result['ok']:
            if result['reason'] == 'depleted':
                plot.standing = 0
            break
        data = result['data']
        cut += data['cut']
        plot.standing = data['standing']
        plot.cut = data['cut_left']
    yield from deposit(world, person)
    return cut


def haul(world, person, plot):
    if not (yield from walk(world, person, plot.pos)):
        return
    yield from charge(world, person, world.content.costs['carry_cut']['stamina'])
    result = yield 'forage', world.content.names[world.content.crop.item]
    if result['ok']:
        plot.cut = result['data']['cut_left']
        yield from deposit(world, person)
        return result['data']['qty']


def refill(world, person, qty, site=None):
    """Only a processor with an order can bring raw input into the kitchen."""
    granary = world.granary
    item = granary.item
    content = world.content
    name = content.names[item]
    if qty > granary.intake(site):
        return
    granary.incoming[site] += qty
    try:
        needed = qty - person.pack.count[item]
        if needed > 0:
            available, pos = granary.source()
            if not available:
                return
            granary.transfers.add(person.slot)
            result = yield from withdraw(world, pos, min(needed, available))
            if not result['ok'] or person.pack.count[item] < qty:
                return
        target = ' @%d,%d' % site if site else ''
        result = yield 'store', f'{name} {qty}{target}'
        return result['ok']
    finally:
        granary.incoming[site] -= qty
        granary.transfers.discard(person.slot)


def process(world, person, project, site=None):
    """Claim inputs through the craft result. Both stores are in reach of home."""
    yield from charge(world, person, project.cost)
    source, amount = project.inputs[0]
    granary = world.granary
    store = granary.kitchens[site]
    raw = source == granary.item
    if raw:
        granary.outgoing[site] += amount
    try:
        if raw:
            short = min(amount, granary.outgoing[site] - store.count[source])
            if short > 0 and not (yield from refill(world, person, short, site)):
                return
        granary.using[person.slot] = store
        result = yield 'craft', project.name + ' @%d,%d' % (site or world.home)
        if result['ok']:
            return result['data']['qty']
    finally:
        granary.using.pop(person.slot, None)
        if raw:
            granary.outgoing[site] -= amount
