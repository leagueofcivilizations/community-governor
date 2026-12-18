"""Mirror first-fitting stacks and their weighted ages (rules §§5–7)."""

from collections import Counter
from dataclasses import dataclass
from math import log2


STORE_SLOTS = 16


class Granary:
    """A ring of stores in meal reach. A raw bin must drain before changing use."""

    def __init__(self, content, pantry):
        self.content = content
        self.pantry = pantry
        self.item = content.crop.item
        self.load = int(content.carry / content.weight[self.item])
        self.stack = content.stack[self.item] - self.load + 1
        self.kitchens = {None: pantry}
        self.limits = Counter()
        self.using = {}
        self.draining = None
        self.bins = {}
        self.incoming = Counter()
        self.outgoing = Counter()
        self.transfers = set()

    @property
    def extra(self):
        return sum(stock.count[self.item] for stock in self.bins.values())

    @property
    def total(self):
        return self.quantity(self.item) + self.extra

    def quantity(self, item):
        return sum(stock.count[item] for stock in self.kitchens.values())

    def food(self, tick):
        return sum(stock.food(tick) for stock in self.kitchens.values())

    def best(self, tick):
        return max(((*stock.best(tick), pos) for pos, stock in self.kitchens.items()),
                   key=lambda choice: choice[0])

    @property
    def limit(self):
        return self.limits.total()

    @property
    def space(self):
        return sum(self.intake(pos) for pos in self.kitchens)

    def intake(self, pos):
        return self.limits[pos] - self.kitchens[pos].count[self.item] - self.incoming[pos]

    @property
    def capacity(self):
        return STORE_SLOTS * self.stack

    def convert(self):
        if self.draining is None:
            self.draining = max(self.bins, key=self.free)
        pos = self.draining
        if self.bins[pos].stacks or self.incoming[pos] or self.outgoing[pos]:
            return
        self.kitchens[pos] = self.bins.pop(pos)
        self.draining = None
        return pos

    @property
    def room(self):
        return sum(self.free(pos) for pos in self.bins)

    def free(self, pos):
        if pos == self.draining:
            return 0
        return self.capacity - self.bins[pos].count[self.item] - self.incoming[pos]

    def destination(self, qty):
        return next((pos for pos in self.bins if self.free(pos) >= qty), None)

    def source(self):
        if self.draining is not None:
            available = self.bins[self.draining].count[self.item] - self.outgoing[self.draining]
            if available > 0:
                return available, self.draining
        return max(((stock.count[self.item] - self.outgoing[pos], pos) for pos, stock in self.bins.items()),
                   default=(0, None))


@dataclass
class Stack:
    item: int
    count: int
    born: float
    quality: str = ''


class Stock:
    def __init__(self, content):
        self.content = content
        self.stacks = []
        self.count = Counter()
        self.pending_meals = Counter()

    def put(self, item, count, born, quality=''):
        paid = min(count, self.pending_meals[item])
        self.pending_meals[item] -= paid
        count -= paid
        if not count:
            return
        self.count[item] += count
        for stack in self.stacks:
            if stack.item == item and stack.quality == quality and stack.count + count <= self.content.stack[item]:
                stack.born += (born - stack.born) * count / (stack.count + count)
                stack.count += count
                return
        self.stacks.append(Stack(item, count, born, quality))

    def take(self, item, count, now, meal=False):
        """Meals take freshest first; transfers take the first stack."""
        choices = [stack for stack in self.stacks if stack.item == item]
        if meal:
            choices.sort(key=lambda stack: -stack.born)
        remaining = count
        age_sum = 0
        for stack in choices:
            used = min(stack.count, remaining)
            age_sum += (now - stack.born) * used
            self.count[item] -= used
            stack.count -= used
            if not stack.count:
                self.stacks.remove(stack)
            remaining -= used
            if not remaining:
                break
        if meal and remaining:
            self.pending_meals[item] += remaining
        return now - age_sum / count

    def expire(self, now):
        for stack in self.stacks.copy():
            if stack.item in self.content.food and not self.content.worth(stack.item, now - stack.born):
                self.stacks.remove(stack)
                self.count[stack.item] -= stack.count

    def load_rows(self, rows, now):
        """Replace stacks from a live `inventory` or `examine` snapshot, preserving freshness."""
        self.stacks.clear()
        self.count.clear()
        self.pending_meals.clear()
        for row in rows:
            name = row.get('key') or row.get('name')
            if name not in self.content.ids:
                continue
            item = self.content.ids[name]
            qty = int(row.get('qty', 0))
            if qty <= 0:
                continue
            fresh = row.get('freshness')
            life = self.content.life[item]
            if item in self.content.food and fresh is not None and 0 < fresh <= 1 and life < float('inf'):
                born = now + life * log2(fresh)
            else:
                born = now
            self.put(item, qty, born, row.get('quality', ''))

    def reconcile(self, rows, now):
        """Store actions return counts, not ages. Discard oldest discrepancies first."""
        actual = Counter()
        for row in rows:
            actual[self.content.ids[row['key']]] += row['qty']
        self.pending_meals.clear()
        if actual == self.count:
            return
        for item, missing in (actual - self.count).items():
            born = now + self.content.life[item] * log2(self.content.rot) if item in self.content.food else now
            self.put(item, missing, born)
        for item, excess in (self.count - actual).items():
            for stack in sorted(self.stacks, key=lambda stack: stack.born):
                if stack.item == item:
                    used = min(stack.count, excess)
                    stack.count -= used
                    self.count[item] -= used
                    excess -= used
                    if not stack.count:
                        self.stacks.remove(stack)
                    if not excess:
                        break

    def food(self, now, unit_cap=float('inf')):
        return sum(stack.count * min(unit_cap, self.content.worth(stack.item, now - stack.born))
                   for stack in self.stacks)

    def best(self, now):
        return max(((self.content.worth(stack.item, now - stack.born), stack.item)
                    for stack in self.stacks if stack.item in self.content.food), default=(0, None))

    def load(self):
        return sum(self.content.weight[stack.item] * stack.count for stack in self.stacks)
