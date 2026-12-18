"""One clock for travel, meals on the road and readiness for the next job."""

from dataclasses import dataclass
from math import ceil

from governor.world import distance


@dataclass(slots=True)
class Trip:
    target: tuple
    work: float
    via: tuple | None
    back: int
    energy: float
    debit: float
    food: float
    delivery: int
    material: bool = False

    def ready(self, cost, rate):
        return self.back + ceil(max(0, cost - self.energy) / rate)

    def funded(self, world):
        """The local setup order covers material inputs inside the charged district."""
        return self.food >= 0 or (self.material and distance(world.home, self.target) <= world.radius)


def crossing(world, start, end, pace):
    if start == end:
        return 0, 0
    steps = distance(start, end)
    cost, ticks = (world.crossings.get((start, end)) or world.crossings.get((end, start))
                   or (steps * world.stride_cost, 0))
    return cost, max(ticks, ceil(steps * pace))


def pace(content, load):
    extra = max(0, min(content.carry, load) - content.free_load)
    return content.walk_ticks + (content.loaded_ticks - content.walk_ticks) * extra / (content.carry - content.free_load)


def quote(person, target, work=0, *, charge=0, via=None, outbound=0, cargo=0, actions=1):
    """Home staging costs time. Only meals outside the pantry debit the cargo."""
    world, content = person.town.world, person.content
    home = world.home or person.pos
    age = person.age(world.tick)
    drain = content.consumption(age)
    rest = content.rest * content.recovery(age, person.food)
    staging = ceil(max(0, min(content.energy, charge) - person.energy) / rest)
    energy = max(person.energy, min(content.energy, charge))
    load = person.pack.load()
    effort, ticks = crossing(world, person.pos, target, pace(content, load + outbound))
    approach = ticks
    if via:
        cost, duration = crossing(world, target, via, pace(content, load + cargo))
        effort += cost
        ticks += duration
        cargo = 0
    cost, duration = crossing(world, via or target, home, pace(content, load + cargo))
    effort += work + cost
    ticks += duration + actions
    short = max(0, effort - energy)
    if short:
        remaining = person.food + person.pack.food(world.tick + ticks) - drain * ticks - effort * content.activity
        road = content.rest * content.recovery(age, remaining)
        ticks += ceil(short / min(rest, road))
    debit = ticks * drain + effort * content.activity
    back = world.tick + staging + ticks
    food = person.food + person.pack.food(back) - debit
    return Trip(target, work, via, back, max(0, energy - effort), debit, food, ticks - approach)


def forage(person, node, count, depot=None):
    world, content = person.town.world, person.content
    target = world.approach(person.pos, node.pos)
    if not target:
        return
    work = content.costs['forage']['stamina'] * count
    charge = 0
    if person.pos == world.home:
        stride = max(world.stride_cost, content.steps.get(world.tiles.get(target), 0))
        charge = 2 * distance(target, person.pos) * stride + work
    trip = quote(person, target, work, charge=charge, via=depot, cargo=count * content.weight[node.item], actions=count)
    trip.material = node.item not in content.food
    return trip


def confirm(person, data):
    """Check the actual route before the first step whenever an outbound detour exceeds straight-line distance."""
    trip, world = person.trip, person.town.world
    if not trip or person.destination != trip.target or person.destination == world.home:
        return True
    steps = data['path_tiles']
    if steps <= distance(person.pos, trip.target):
        return True
    key = person.pos, trip.target
    cost, ticks = world.crossings.get(key, (0, 0))
    world.crossings[key] = max(cost, steps * world.stride_cost), max(ticks, data['eta_ticks'])
    if trip.material:
        if person.pos != world.home:
            return True
        revised = quote(person, trip.target, trip.work)
        if (steps <= world.radius or revised.food >= 0) and person.town.roster.allows(person, revised):
            return True
    else:
        content = person.content
        if not world.built or world.granary.food(world.tick) < content.meal:
            return True
        revised = quote(person, trip.target, trip.work, via=trip.via)
        age = person.age(world.tick)
        rest = content.rest * content.recovery(age, person.food)
        out_effort = steps * world.stride_cost
        out_ticks = data['eta_ticks'] + ceil(max(0, out_effort - person.energy) / rest)
        out_debit = out_ticks * content.consumption(age) + out_effort * content.activity
        survival = person.food + person.pack.food(world.tick + out_ticks)
        if survival > out_debit + content.meal and person.town.roster.allows(person, revised):
            return True
    person.town.obs.decision(world.tick, person, 'recall',
                             f'route={steps} back={revised.back} debit={revised.debit:.0f}')
    return False


def refresh(person):
    """Reprice the remaining path at results, movement and meal events."""
    world = person.town.world
    if not world.home:
        return
    trip = person.trip
    if person.destination:
        target = person.destination
        if target == world.home:
            person.trip = quote(person, target)
        elif trip and target == trip.target:
            person.trip = quote(person, target, trip.work, via=trip.via)
            person.trip.material = trip.material
        else:
            person.trip = quote(person, target)
    elif person.pos != world.home:
        if trip and person.pos == trip.target and not person.reply:
            person.trip = quote(person, person.pos, trip.work, via=trip.via)
        else:
            person.trip = quote(person, world.home)
