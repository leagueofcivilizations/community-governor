"""Count mouths by age band. Only changed hands need a new offer between meals."""

from bisect import bisect_right, insort
from math import ceil, inf

from governor.content import ADULT, ADULT_DRAIN, CHILD_BAND, RETIRE
from governor.world import distance
from . import trips


class Call:
    """One kitchen deadline. Count serial batches a returning hand can actually finish."""

    def __init__(self, recipe, deadline, batches):
        self.deadline = deadline
        self.recipe = recipe
        self.batches = batches
        self.hands = {}
        self.capacity = 0

    def capacity_of(self, offer, trip):
        if not offer or not offer.tools.issuperset(self.recipe.tools):
            return 0
        back, energy = (trip.back, trip.energy) if trip else (offer.tick, offer.stamina)
        window = min(self.deadline, offer.retire) - back
        if window <= 0:
            return 0
        return min(window, int((energy + (window - 1) * offer.rest) / self.recipe.cost))

    def update(self, slot, offer, trip):
        batches = self.capacity_of(offer, trip)
        self.capacity += batches - self.hands.pop(slot, 0)
        if batches:
            self.hands[slot] = batches

    def allows(self, slot, offer, trip):
        required = self.batches
        other = self.capacity - self.hands.get(slot, 0)
        return other >= required or other + self.capacity_of(offer, trip) >= required


class Roster:
    def __init__(self, town):
        self.town = town
        self.births = []
        self.offers = {}
        self.order = {}
        self.arrivals = 0
        self.calls = {}
        self.windows = ()

    def window(self, orders, deadline):
        """Tool-qualified labor is a subset of the general labor at the same deadline."""
        farm = self.town.farm
        calls = {}
        for stage, (_, recipe) in farm.lines.items():
            count = orders[stage]
            if not recipe.tools:
                count += sum(ceil(orders[other] * project.cost / recipe.cost)
                             for other, (_, project) in farm.lines.items() if project.tools)
            calls[stage] = Call(recipe, deadline, count)
        return calls

    def schedule(self, workers, orders, deadline, first=None, close=None):
        """The seasonal minimum is a prefix of the service order, not a second order."""
        self.calls = self.window(orders, deadline)
        self.windows = tuple(self.calls.values())
        if first and close < deadline:
            self.windows += tuple(self.window(first, close).values())
        for slot in workers:
            offer = self.offers[slot]
            self.cover(slot, offer, offer.trip)

    def cover(self, slot, offer, trip):
        for call in self.windows:
            call.update(slot, offer, trip)

    def relief(self, slot):
        covered = all(slot not in call.hands or len(call.hands) > 1 for call in self.calls.values())
        if covered == (slot in self.town.farm.essential) and slot in self.town.members:
            ready = ' '.join(f'{stage.name}={len(call.hands)}' for stage, call in self.calls.items())
            self.town.obs.decision(self.town.world.tick, self.town.members[slot], 'roster-relief',
                                   f'relief={covered} {ready}')
        return covered

    def allows(self, person, trip, birth=False):
        slot = person.slot
        offer = self.offers.get(slot)
        if birth and any(len(call.hands) <= int(slot in call.hands) for call in self.calls.values()):
            return False
        for call in self.windows:
            if not birth and slot not in call.hands:
                continue
            if not call.allows(slot, offer, trip):
                self.town.obs.decision(self.town.world.tick, person, 'roster-denied',
                                       f'{call.recipe.name} due={call.deadline} need={call.batches} '
                                       f'others={call.capacity - call.hands.get(slot, 0)} back={trip.back} '
                                       f'returning={call.capacity_of(offer, trip)}')
                return False
        return True

    def commit(self, person, trip):
        """Reserve now, before the next worker in this same action frame bids."""
        person.trip = trip
        self.cover(person.slot, self.offers.get(person.slot), trip)

    def join(self, person):
        insort(self.births, (person.born, person.slot))
        self.arrivals += 1
        self.order[person.slot] = self.arrivals

    def leave(self, person):
        self.births.remove((person.born, person.slot))
        self.offers.pop(person.slot, None)
        self.cover(person.slot, None, None)
        del self.order[person.slot]

    def price(self, tick, horizon):
        """Two cutoffs per band: now and when the oldest child can work."""
        town, births = self.town, self.births
        content = town.content
        year = content.year

        def through(date):
            return bisect_right(births, (date, inf))

        adult = through(tick - ADULT * year)
        next_adult = births[adult][0] + ADULT * year if adult < len(births) else tick + ADULT * year
        retired = through(next_adult - RETIRE * year - 1)
        town.continuing = adult - retired
        town.minimum = town.continuing
        service = (RETIRE - ADULT) * year
        for index in range(retired, through(tick - service - 1)):
            adults_at_exit = through(births[index][0] + service)
            town.minimum = min(town.minimum, adults_at_exit - index - 1)
        rate = 0
        growth = content.consumption(horizon)
        bridge = content.consumption((next_adult - tick) / year)
        end = future_end = len(births)
        for age in range(0, ADULT, CHILD_BAND):
            start = through(tick - (age + CHILD_BAND) * year)
            future = max(adult, through(next_adult - (age + CHILD_BAND) * year))
            demand = content.consumption(age)
            rate += (end - start) * demand
            growth += (end - start) * (content.consumption(age + horizon) - demand)
            bridge += (future_end - future) * demand
            end, future_end = start, future
        bridge += (future_end - adult) * content.consumption(ADULT)
        adults = 0
        for edge, factor in ADULT_DRAIN:
            start = through(tick - edge * year)
            adults += (end - start) * content.drain * factor
            end = start
        adults += end * content.consumption(RETIRE)
        town.rate = rate + adults
        town.added_rate = growth
        town.bridge_rate = bridge + adults
        return sorted((slot for _, slot in births[end:adult]), key=self.order.get)

    def update(self, person):
        self.town.people.dirty.discard(person.slot)
        if person.destination or (self.town.world.home and person.pos != self.town.world.home):
            trips.refresh(person)
        if person.worker(person.updated):
            offer = self.offers[person.slot] = Offer(person, self.town)
            if self.town.expedition and person in self.town.expedition.party:
                offer = None
            self.cover(person.slot, offer, person.trip)
        else:
            if self.offers.pop(person.slot, None):
                self.cover(person.slot, None, None)

    def plan(self, tick, horizon):
        town = self.town
        if town.crossed(tick, town.content.season):
            self.births = sorted((person.born, person.slot) for person in town.members.values())
            for person in town.members.values():
                town.people.touch(person, tick)
                person.pack.expire(tick - 1)
        slots = self.price(tick, horizon)
        meal = town.crossed(tick, town.content.period)
        if meal and town.waiting:
            for slot in town.waiting.difference(slots):
                town.people.wake(town.members[slot], tick)
        for slot in slots:
            if ((meal and slot not in town.waiting) or slot in town.people.touched or slot not in self.offers
                    or tick >= self.offers[slot].review):
                person = town.members[slot]
                town.people.touch(person, tick)
                self.update(person)
        return slots


class Offer:
    """A crew bid stays valid while a hand rests or waits for a result."""

    def __init__(self, person, town):
        self.slot = person.slot
        self.trip = person.trip
        self.tick = person.updated
        self.stamina = person.energy
        self.rest = town.content.rest * town.content.recovery(person.age(person.updated), person.food)
        self.born = person.born
        self.retire = self.born + RETIRE * town.content.year
        self.review = next(self.born + edge * town.content.year for edge, _ in ADULT_DRAIN
                           if self.born + edge * town.content.year > person.updated)
        fed = (person.food - town.content.hungry) / town.content.drain
        self.review = min(self.review, person.updated + fed - town.content.period)
        self.steps = distance(person.pos, town.world.home) if town.world.home else 0
        self.standby = person.standby
        self.busy_until = 0 if self.standby else person.due
        self.tools = {tool for tool in town.farm.tools if person.pack.count[tool]}
        self.rate = person.recovery()
        self.base = person.energy - self.rate * person.updated

    def energy(self, tick):
        return self.base + self.rate * tick

    def local(self, tick):
        return not self.steps and self.busy_until <= tick
