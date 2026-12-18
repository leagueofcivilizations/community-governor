"""Flat slots and a lazy-cancelling heap. Only results, news and deadlines wake jobs."""

from heapq import heappop, heappush
from math import inf

from governor.content import ADULT, FOUNDER_AGE, RETIRE
from governor.world import Stock


class Person:
    def __init__(self, content, ident, slot, pos, born, updated=0):
        self.content = content
        self.ident = ident
        self.slot = slot
        self.born = born
        self.pos = pos
        self.pack = Stock(content)
        self.energy = content.energy
        self.food = content.full
        self.rate = content.idle
        self.updated = max(born, updated)
        self.due = inf
        self.job = None
        self.destination = self.trip = None
        self.town = None
        self.standby = False
        self.reply = None

    def age(self, tick):
        return (tick - self.born) / self.content.year

    def worker(self, tick):
        return ADULT <= self.age(tick) < RETIRE

    def recovery(self):
        return self.rate * self.content.recovery(self.age(self.updated), self.food)

    def advance(self, tick):
        elapsed = tick - self.updated
        if elapsed > 0:
            self.food = max(0, self.food - elapsed * self.content.consumption(self.age(self.updated)))
            self.energy = min(self.content.energy, self.energy + elapsed * self.recovery())
            self.updated = tick

    def execute(self, town):
        while True:
            assigned = self.job is None
            if assigned:
                self.job = town.assign(self)
                self.reply = None
            try:
                answer, self.reply = self.reply, None
                return self.job.send(answer)
            except StopIteration:
                self.job = None
                self.trip = None
                if assigned:
                    return town.next_plan


class People:
    def __init__(self, content):
        self.content = content
        self.slots = []
        self.live = {}
        self.heap = []
        self.touched = set()
        self.dirty = set()

    def register(self, ident, pos, tick, founder=False, town=None):
        born = tick - FOUNDER_AGE * self.content.year if founder else tick
        person = Person(self.content, ident, len(self.slots), pos, born, tick)
        if founder:
            person.pack.put(self.content.stone, 1, tick)
        self.slots.append(person)
        self.live[ident] = person
        self.join(person, town or self.origin)
        self.touch(person, tick)
        self.wake(person, tick)
        return person

    def join(self, person, town):
        if person.town:
            person.town.roster.leave(person)
            del person.town.members[person.slot]
        person.town = town
        town.members[person.slot] = person
        town.roster.join(person)
        town.obs.peak = max(town.obs.peak, len(town.members))

    def touch(self, person, tick):
        self.touched.add(person.slot)
        self.dirty.add(person.slot)
        person.advance(tick)

    def remove(self, person):
        person.town.roster.leave(person)
        del person.town.members[person.slot]
        del self.live[person.ident]
        self.slots[person.slot] = None
        if person.job:
            person.job.close()

    def wake(self, person, tick):
        if tick < person.due:
            person.due = tick
            heappush(self.heap, (tick, person.slot))

    def next_due(self):
        while self.heap:
            tick, slot = self.heap[0]
            person = self.slots[slot]
            if person is not None and tick == person.due:
                return tick
            heappop(self.heap)
        return inf

    def decisions(self, tick):
        actions = []
        while self.next_due() <= tick:
            _, slot = heappop(self.heap)
            person = self.slots[slot]
            person.due = inf
            self.touch(person, tick)
            task = person.execute(person.town)
            if task is None:
                continue
            if isinstance(task, int):
                self.wake(person, max(tick + 1, task))
            else:
                verb, arg = task
                actions.append(dict(puppet_id=person.ident, action=verb, arg=arg))
        for slot in list(self.dirty):
            person = self.slots[slot]
            if person:
                person.town.roster.update(person)
        self.dirty.clear()
        return actions
