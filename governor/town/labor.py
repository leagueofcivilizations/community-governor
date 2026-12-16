"""One town's worker-ticks, at dispatch and at the annual crop boundary."""

from math import ceil

from governor.content import ADULT, CHILD_BAND


class Labor:
    def __init__(self, town):
        self.town = town
        self.period = town.content.period
        self.child_rate = sum(town.content.consumption(age) * CHILD_BAND
                              for age in range(0, ADULT, CHILD_BAND)) / ADULT
        self.clock = self.raw = self.work = self.left = 0
        self.receipts = 0
        self.priority = {}

    def price(self, workers, ticks_per_seed):
        """Quote an offer and a departure against the same annual labor balance."""
        town = self.town
        farm, content = town.farm, town.content
        self.price_per_seed = ticks_per_seed
        self.left = workers * self.period
        self.priority.clear()
        self.clock = self.raw = self.work = self.receipts = 0
        party = len(town.expedition.party) if town.expedition else 0
        self.annual = (town.continuing - party) * content.year
        self.firm = int(self.annual / ticks_per_seed)
        self.surplus = self.annual - farm.seed_need * ticks_per_seed
        self.balance = self.annual - farm.bridge * ticks_per_seed
        minimum = (town.minimum - party) * content.year
        self.support = min(farm.land, int(max(0, minimum - farm.offer_ticks) / ticks_per_seed))
        per_food = farm.seed_need * ticks_per_seed / farm.annual
        self.child = self.child_rate * content.year * town.flow.meal_cost * per_food
        base = town.rate * content.year * town.flow.meal_cost * per_food
        obligation = max(farm.bridge * ticks_per_seed, base + self.child)
        self.required = ceil((obligation + farm.offer_ticks) / content.year)
        self.after_birth = min(minimum, farm.land * ticks_per_seed) - farm.offer_ticks - obligation

    def commission(self, hands):
        """Departing workers are lost for the whole crop, not just the walk."""
        cost = hands * self.town.content.year
        if self.left < hands * self.period or self.balance < cost:
            return False
        self.balance -= cost
        self.take(hands)
        self.after_birth -= cost
        return True

    def take(self, hands):
        count = min(hands, self.left // self.period)
        self.left -= count * self.period
        return count

    def supplement(self, hands):
        """An open shift isn't spare labor if the standing order needs its recharge."""
        town = self.town
        if town.flow.baked and (town.world.fields or town.farm.pipeline) and self.surplus < 0:
            return 0
        return self.take(hands)

    def pull(self, stored, waiting, room, growing, cutting):
        """Reserve the next service before the seasonal crews bid for shifts.

        Work is measured in net worker-ticks including recharge. A shift is
        indivisible, but a batch that can wait one dispatch need not evict
        a seasonal worker. Missing inputs pull upstream, never phantom cooks.
        """
        town = self.town
        farm, buffers, content = town.farm, town.buffers, town.content
        drain = town.budget / content.season
        self.clock = stored / drain
        gap = town.target + drain * self.period - stored - farm.pipeline
        units_due = ceil(town.crop_share(gap) / buffers.value[farm.crop.item])
        self.receipts = min(waiting, room, units_due)
        units = ceil(max(0, buffers.ready - stored) / buffers.value[buffers.food])
        if not units:
            return
        service = max(self.period, buffers.lead - len(farm.lines) * self.period)
        for stage, (item, recipe) in reversed(farm.lines.items()):
            source, amount = recipe.inputs[0]
            batches = ceil(units / recipe.output)
            available = farm.granary.total - farm.bank if source == farm.crop.item else farm.granary.quantity(source)
            runnable = max(0, min(batches, available // amount) - stage.pending)
            ticks = stage.ticks(runnable * recipe.output)
            self.work += ticks
            if ticks and self.clock < self.period + self.work:
                self.priority[stage] = min(runnable, ceil(ticks / max(service, self.clock)))
            units = max(0, batches * amount - available) if batches else 0

        self.raw = units
        if not units:
            return
        deadline = max(self.period, self.clock + farm.pipeline / drain - service)
        loads = min(waiting, room, units)
        if loads:
            ticks = farm.haul.ticks(loads)
            self.work += ticks
            self.priority[farm.haul] = min(ceil(loads / farm.load), ceil(ticks / deadline))
        if cutting and units > waiting:
            cut = min(units - waiting, sum(plot.standing for plot in growing))
            ticks = farm.reap.ticks(cut)
            self.work += ticks
            self.priority[farm.reap] = min(len(growing), ceil(ticks / buffers.lead))

    def haul_crew(self, waiting, plots, loads, deadline):
        """One trip serves meal, reserve and field clearance. Don't add the three quotes."""
        farm = self.town.farm
        stage = farm.haul
        seats = min(plots, loads)
        clearance = stage.size(min(waiting, loads * farm.load), seats, deadline)
        reserve = min(ceil(self.receipts / farm.load), ceil(stage.ticks(self.receipts) / self.period))
        stage.required = min(seats, max(clearance, reserve, self.priority.get(stage, 0)))
        return stage.required

    def schedule(self, stage, hands):
        """Keep the seats of earlier links free when matching field bids."""
        remaining = self.left // self.period
        for link, count in self.priority.items():
            if link is stage:
                break
            remaining -= count
        reserved = max(0, min(hands, remaining, self.priority.pop(stage, 0)))
        free = self.left // self.period - sum(self.priority.values())
        return self.take(max(reserved, min(free, hands)))
