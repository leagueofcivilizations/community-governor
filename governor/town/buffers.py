"""Translate the reserve and the service buffer through a single recipe chain."""

from collections import Counter
from math import ceil, log

from governor.world.stock import STORE_SLOTS


class Buffers:
    def __init__(self, content, horizon):
        self.content = content
        self.horizon = horizon
        self.food = content.chain[-1][0]
        self.batch_input = 1
        self.batch_energy = 0
        self.value = {self.food: content.food[self.food]}
        for item, recipe in reversed(content.chain):
            source, amount = recipe.inputs[0]
            batches = ceil(self.batch_input / recipe.output)
            self.batch_energy += batches * recipe.cost
            self.batch_input = batches * amount
            self.value[source] = self.value[item] * recipe.output / amount
        self.hold = max(self.value, key=lambda item: 2 ** (-horizon / content.life[item]))
        self.lead = self.ready = 0
        batch = content.chain[-1][1].output
        slots = (STORE_SLOTS - 1) // len(self.value)
        batches = slots * (content.stack[self.food] - batch) // (batch + 1)
        self.capacity = max(1, batches) * batch * self.value[self.food]

    def price(self, budget, lines):
        """One finished batch, including replenishing stamina and a dispatch per stage."""
        content = self.content
        units = content.chain[-1][1].output
        ticks = 0
        for stage, (item, recipe) in reversed(lines.items()):
            if item == self.hold:
                break
            batches = ceil(units / recipe.output)
            ticks += content.period + batches * recipe.output * content.day / stage.rate
            units = batches * recipe.inputs[0][1]
        self.lead = min(self.horizon, ceil(ticks) or self.horizon)
        self.ready = budget * self.lead / content.season
        durable = budget * (self.horizon - self.lead) / content.season
        return log(2) * content.season * (durable / content.life[self.hold] +
                                         self.ready / content.life[self.food])

    def convertible(self, stock, bank):
        """Only complete batches in store, never field stock or planting seed."""
        units = max(0, stock[self.content.crop.item] - bank)
        for item, recipe in self.content.chain:
            units = units // recipe.inputs[0][1] * recipe.output
            if item != self.food:
                units += stock[item]
        return units * self.value[self.food]

    def orders(self, lines, granary, bank, shortfall):
        """Split whole bakes, not ingredients. Only the seed bank and crews are shared."""
        batch = self.content.chain[-1][1].output * self.value[self.food]
        demand = ceil(max(0, shortfall) / batch)
        raw = max(0, granary.total - bank)
        bins = max(0, granary.extra - max(0, bank - granary.quantity(granary.item)))
        for stage in lines:
            stage.orders.clear()
        for index, site in enumerate(granary.kitchens):
            share = ceil(demand / (len(granary.kitchens) - index))
            local = granary.kitchens[site].count[granary.item]
            supply = min(raw, local + bins)
            self.reserve(lines, granary, site, supply, share * self.content.chain[-1][1].output)
            demand -= share
            raw -= granary.limits[site]
            bins = max(0, bins - max(0, granary.limits[site] - local))
        for stage, (_, recipe) in reversed(lines.items()):
            yield stage, recipe, sum(stage.orders.values())

    def reserve(self, lines, granary, site, supply, units):
        """Reserve output space and outstanding work at this chest only."""
        content = self.content
        pantry = granary.kitchens[site]
        stock = pantry.count
        raw = granary.item
        occupied = Counter(stack.item for stack in pantry.stacks)
        reserved = {raw: max(1, occupied[raw], ceil((stock[raw] + granary.incoming[site]) / granary.stack))}
        pending = {stage: stage.pending if len(granary.kitchens) == 1 else stage.pending_at[site] for stage in lines}
        for stage, (item, recipe) in lines.items():
            batch = recipe.output + int(item in content.food)
            fill = content.stack[item] - batch + 1
            reserved[item] = max(1, occupied[item], ceil((stock[item] + pending[stage] * batch) / fill))
        wild = sum(count for item, count in occupied.items() if item not in reserved)
        spare = STORE_SLOTS - max(1, wild) - sum(reserved.values())
        for stage, (item, recipe) in reversed(lines.items()):
            source, amount = recipe.inputs[0]
            batch = recipe.output + int(item in content.food)
            fill = content.stack[item] - batch + 1
            slots = reserved[item] + spare // len(reserved)
            fits = max(0, (slots * fill - stock[item]) // batch)
            wanted = min(ceil(units / recipe.output), fits)
            used = ceil((stock[item] + wanted * batch) / fill)
            spare -= max(0, used - reserved.pop(item))
            available = stock[source]
            if source == raw:
                cap = max(0, reserved[raw] + spare) * granary.stack
                available = min(wanted, supply // amount, cap // amount) * amount
                granary.limits[site] = available
            batches = min(wanted, available // amount) - pending[stage]
            if batches > 0:
                stage.orders[site] = batches
            units = max(0, wanted * amount - available)
