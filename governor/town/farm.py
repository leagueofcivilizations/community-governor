"""One annual crop, a stock between operations, and a deadline for each crew."""

from collections import Counter, deque
from itertools import accumulate
from math import ceil, exp, log

from governor import jobs
from governor.jobs import fields
from governor.world import Field, Stock, distance
from . import trips


def tend_gain(content, plot, tick, arrival, offset=0):
    """Extra cut at harvest, at neutral latitude/weather (rules §10, 95% maturity)."""
    crop = content.crop
    phase = (tick + offset) % content.year
    visit = phase + max(arrival, plot.renew) - tick
    remaining = covered = 0
    for start, end in crop.growth:
        start, end = max(start, phase), min(end, crop.harvest[0])
        remaining += max(0, end - start)
        covered += max(0, min(end, visit + content.tending) - max(start, visit))
    if not covered or not 0 < plot.standing < plot.capacity:
        return 0
    rate = log(19 * (plot.capacity / plot.seeds - 1)) / crop.maturity
    odds = plot.capacity / plot.standing - 1

    def cut(tended):
        effective = tended + (remaining - tended) * crop.untended
        return plot.capacity / (1 + odds * exp(-rate * effective))

    return cut(covered) - cut(0)


class Stage:
    """Quantities are output units. A crew must drain the queue by its deadline."""

    def __init__(self, content, years, name, units, cost):
        self.content = content
        self.name = name
        self.rate = units * content.day * content.rest / cost
        self.produced = self.days = 0
        self.crew = self.remaining = self.required = 0
        self.pending = 0
        self.orders = {}
        self.pending_at = Counter()
        self.peak = self.assigned = 0
        self.tools = self.ready = 0
        self.samples = deque(maxlen=years * content.year // content.season)

    def reset(self, tick, elapsed, season=False):
        self.assigned += self.crew * elapsed
        self.peak = max(self.peak, self.crew)
        self.crew = self.remaining = self.required = 0
        if not self.samples or season or (tick - 1) % self.content.season == 0:
            self.samples.append((self.produced, self.days))

    def size(self, units, batches, ticks):
        self.remaining = units
        self.required = min(batches, ceil(self.ticks(units) / max(1, ticks)))
        return self.required

    def ticks(self, units):
        return units * self.content.day / self.rate

    def work(self, world, person, task, plot=None, site=None):
        """Charge borrowed stamina at its replacement time, even in a short burst."""
        start, energy = world.tick, person.energy
        if plot:
            plot.busy = True
        else:
            self.pending += 1
            self.pending_at[site] += 1
        try:
            units = yield from task
            if units:
                ticks = world.tick - start + (energy - person.energy) / self.content.rest
                self.days += max(1, ticks) / self.content.day
                self.produced += units
                produced, days = self.samples[0]
                self.rate = (self.produced - produced) / (self.days - days)
        finally:
            if plot:
                plot.busy = False
                if not (plot.standing or plot.cut):
                    world.fields.pop(plot.pos, None)
            else:
                self.pending -= 1
                self.pending_at[site] -= 1


class Farm:
    def __init__(self, town, years):
        self.town = town
        self.world = town.world
        self.content = content = town.content
        self.crop = crop = content.crop
        self.sow = Stage(content, years, 'sow', crop.seeds, content.costs['plant']['stamina'])
        self.tend = Stage(content, years, 'tend', 1, content.costs['tend']['stamina'])
        self.reap = Stage(content, years, 'reap', crop.cut, content.costs['reap']['stamina'])
        self.granary = self.world.granary
        self.load = self.granary.load
        self.haul = Stage(content, years, 'haul', self.load, content.costs['carry_cut']['stamina'])
        self.lines = {Stage(content, years, recipe.name, recipe.output, recipe.cost): (item, recipe)
                      for item, recipe in content.chain}
        self.stages = [self.sow, self.tend, self.reap, self.haul, *self.lines]
        self.tools = {tool for _, recipe in content.chain for tool in recipe.tools}
        self.essential = set()
        self.tool_for = {content.recipes[tool][0]: tool for tool in self.tools}
        self.stations = set()
        self.assignments = {}
        self.builder = self.project = None
        self.annex = None
        self.annual = self.goal = self.bank = self.reserved_seeds = self.pipeline = 0
        self.gaps = deque(maxlen=content.year // content.season)
        self.recovery = 0
        self.planted = self.capacity = self.ripe = self.harvest_capacity = 0
        self.targets = {}
        self.carryover = 0
        self.room = self.waiting = 0
        self.shifts = {}
        self.sowing = None
        self.baked_at = 0
        self.last_baked = self.served = 0
        self.workspaces = 1
        self.saturated = False
        self.handoff = {}
        self.awaiting_crop = False
        self.land = 0
        self.survey = None
        self.distances = []
        self.offer_ticks = 0
        if self.world.stone:
            site = self.world.approach(self.world.home, self.world.stone, content.birth_range)
            steps = distance(self.world.home, site)
            self.offer_ticks = 2 * steps * (content.loaded_ticks + self.world.stride_cost / content.rest)

    def received(self, item, tick):
        """Wake a blocked first batch once per input, not on every receipt."""
        if item == self.town.buffers.food:
            self.baked_at = tick
            self.awaiting_crop = False
        if item == self.crop.item and self.awaiting_crop and self.stored_food() > self.town.budget:
            self.awaiting_crop = False
            self.town.next_plan = tick + 1
        if item in self.handoff and self.granary.quantity(item) >= self.handoff[item]:
            del self.handoff[item]
            self.town.next_plan = tick + 1

    def budget(self, workers):
        """Work from edible demand through whole batches to net seed multiplication."""
        town, content = self.town, self.content
        self.annual = ceil(content.year * (town.budget + town.growth + town.upkeep) / content.season) + self.recovery
        food = content.chain[-1][0]
        units = ceil(self.annual / content.food[food])
        for item, recipe in reversed(content.chain):
            batches = ceil(units / recipe.output)
            self.targets[item] = batches * recipe.output
            units = batches * recipe.inputs[0][1]
        self.targets[self.crop.item] = units
        capacity = self.capacity / self.planted if self.planted else self.crop.capacity
        fill = self.ripe / self.harvest_capacity if self.harvest_capacity else 1
        yield_per_seed = capacity * fill
        surplus = max(1, yield_per_seed - 1)
        self.seed_need = ceil(units / surplus)
        bridge = town.bridge_rate * content.season * town.flow.meal_cost
        self.bridge = max(self.seed_need, ceil(self.seed_need * bridge / town.budget))
        processing = sum(self.targets[item] / stage.rate for stage, (item, _) in self.lines.items())
        labor = 1 / self.sow.rate + yield_per_seed / self.reap.rate
        labor += max(0, yield_per_seed - self.load / self.crop.seeds) / self.haul.rate
        labor += surplus * processing / units
        days = workers * content.year / content.day
        self.seed_limit = int(days / labor)
        self.goal = min(self.seed_need, self.seed_limit)
        self.spare = workers - ceil(self.goal * labor * content.day / content.year)
        if self.world.plots and self.world.plots is not self.survey:
            self.survey = self.world.plots
            self.land = len(self.survey) * self.crop.seeds
            self.distances = list(accumulate(distance(self.world.home, pos) for pos in self.survey))
        self.expansion = self.extra_travel(units)
        labor_ticks = labor * content.day + self.expansion
        town.labor.price(workers - int(town.parent is not None), labor_ticks)
        self.firm = town.labor.firm
        self.support = town.labor.support
        cutting = self.goal * yield_per_seed / self.reap.rate * content.day / max(1, workers)
        self.preparation = max(0, cutting - (self.crop.harvest[1] - self.crop.harvest[0]))

    def extra_travel(self, units):
        """Extra ticks per seed for the larger crop before the next adult joins."""
        world, content = self.world, self.content
        if self.bridge <= self.seed_need or not self.distances:
            return 0

        def mean_steps(seeds):
            count = min(len(self.distances), ceil(seeds / self.crop.seeds))
            return self.distances[count - 1] / count

        farther = mean_steps(self.bridge) - mean_steps(self.seed_need)
        gross = (1 + units / self.seed_need) * self.crop.seeds
        trips = 1 + ceil(gross / self.load)
        step_ticks = content.walk_ticks + world.stride_cost / content.rest
        return 2 * farther * step_ticks * trips / self.crop.seeds

    def allocate(self, available, stage, offers):
        seats = self.town.labor.schedule(stage, len(offers))
        for offer in offers[:seats]:
            if offer.standby:
                self.town.people.wake(self.town.members[offer.slot], self.world.tick)
            self.assignments[offer.slot] = stage
            del available[offer.slot]
            stage.crew += 1

    def stored_food(self):
        buffers = self.town.buffers
        stock = self.world.store.count
        if len(self.granary.kitchens) > 1:
            stock = {item: self.granary.quantity(item) for item in buffers.value}
        return buffers.convertible(stock, self.bank - self.granary.extra)

    def convertible(self):
        calls = self.town.roster.calls
        if any(stage not in calls or not calls[stage].hands or not self.stations.issuperset(recipe.stations)
               for stage, (_, recipe) in self.lines.items()):
            return 0
        return self.stored_food()

    def haul_room(self, growing, cut, cutting):
        """Only annexes receive harvests. Allow for reapers returning with full packs."""
        self.room = self.granary.room
        incoming = sum(plot.busy for plot in cut) + (len(growing) if cutting else 0)
        return max(0, self.room - incoming * self.load)

    def inventory(self, phase):
        """Standing crop is seasonal. Cut grain waits indefinitely for a hauler."""
        world, crop = self.world, self.crop
        growing = []
        cut = []
        for plot in list(world.fields.values()):
            if phase >= crop.harvest[1] and plot.standing:
                self.town.obs.add('lost', plot.standing)
                plot.standing = 0
            if plot.standing:
                growing.append(plot)
            if plot.cut:
                cut.append(plot)
            if not (plot.standing or plot.cut or plot.busy):
                del world.fields[plot.pos]

        planted = sum(plot.seeds for plot in growing)
        remaining = max(0, self.goal - planted - self.reserved_seeds)
        self.bank = remaining if phase < crop.harvest[0] else self.goal
        waiting = sum(plot.cut for plot in cut)
        self.waiting = waiting * self.town.buffers.value[crop.item]
        self.pipeline = self.stored_food()
        if phase == crop.harvest[0] + 1:
            self.carryover = self.pipeline
        return growing, cut, waiting, remaining

    def plan(self, tick, workers, elapsed):
        """Price meal work first, then match the nearest field bids within that budget."""
        world, content, crop = self.world, self.content, self.crop
        phase = world.phase(tick)
        self.spring_end = tick - phase + crop.sow[1]
        self.close = tick - phase + crop.harvest[1]
        harvest = (crop.harvest[0] - phase) % content.year or content.year
        spring = crop.sow[0] <= phase < crop.sow[1]
        cutting = crop.harvest[0] <= phase < crop.harvest[1]
        self.assignments.clear()
        self.shifts.clear()
        season = self.town.crossed(tick, content.season)
        for stage in self.stages:
            stage.reset(tick, elapsed, season)
        stored_food = self.granary.food(tick - 1)
        if season:
            gap = self.town.target - stored_food - self.stored_food()
            self.gaps.append(max(0, gap))
            if spring:
                debt = sum(self.gaps) / len(self.gaps)
                self.recovery = ceil(self.town.crop_share(debt) * content.year / self.town.buffers.horizon)
        self.budget(len(workers) + int(self.town.parent is not None))
        if not spring:
            self.sowing = None
        elif self.sowing is None:
            self.sowing = self.goal
        else:
            self.goal = self.sowing
        if not world.built:
            return workers

        growing, cut, waiting, remaining = self.inventory(phase)
        stored = self.granary.total
        labor = self.town.labor
        loads = self.haul_room(growing, cut, cutting) // self.load
        labor.pull(stored_food, waiting, loads * self.load, growing, cutting)
        self.resize(tick)
        offers = self.town.roster.offers
        available = {slot: offers[slot] for slot in workers}
        nearby = None
        building = self.annex and self.builder in available
        if building:
            del available[self.builder]
            labor.take(1)

        def crew(stage, size):
            nonlocal nearby
            if not size:
                return
            if nearby is None:
                nearby = sorted(available.values(), key=lambda offer: (offer.steps, offer.busy_until > tick,
                                -min(content.energy, offer.energy(tick))))
            ready = [offer for offer in nearby if offer.slot in available]
            self.allocate(available, stage, ready[:size])

        opening = (world.calendar_tick(tick) - 1) // content.season * content.season - world.calendar_offset
        self.awaiting_crop = (self.baked_at <= opening and self.pipeline <= self.town.budget
                              and self.town.next_plan > opening + content.season)
        last_dispatch = opening + content.season - self.town.buffers.lead - content.period
        first_due = tick >= last_dispatch and self.baked_at <= opening and self.pipeline > self.town.budget
        if cutting:
            units = sum(plot.standing for plot in growing)
            size = self.reap.size(units, len(growing), self.close - tick)
            crew(self.reap, max(size, labor.priority.get(self.reap, 0)))
        if spring and remaining and stored:
            units = min(remaining, stored)
            sowers = self.sow.size(units, ceil(units / crop.seeds), self.spring_end - tick)
            crew(self.sow, sowers)

        projects = self.processors(available, workers, first_due)
        deadline = harvest - self.preparation - len(self.lines) * content.period
        crew(self.haul, labor.haul_crew(waiting, len(cut), loads, deadline))

        if not (stored or growing or cut or self.reserved_seeds):
            projects.append(crop.item)
        if not self.annex and (not self.granary.bins or waiting > self.room):
            self.annex = world.annex()
        if self.annex:
            projects.insert(0, content.storage)
        self.project = next(iter(projects), None)
        if not building and self.project is not None and available:
            if self.project in self.tool_for:
                tool = self.tool_for[self.project]
                candidates = [slot for slot, offer in available.items() if tool not in offer.tools
                              and offer.retire > tick + self.town.buffers.horizon]
                if self.builder not in candidates:
                    self.builder = max(candidates, key=lambda slot: available[slot].born, default=None)
            elif self.builder not in available:
                self.builder = next(iter(available))
            if available.pop(self.builder, None):
                labor.take(1)
        elif not building:
            self.builder = None
        if growing and phase < crop.harvest[0]:
            if harvest >= content.tending and self.spare > 0:
                self.dry = [plot for plot in reversed(growing) if not plot.busy and plot.renew <= tick]
                visits = len(self.dry)
                crew(self.tend, self.tend.size(visits, min(visits, self.spare), content.period))
            acts = sum(ceil(plot.capacity / crop.cut) for plot in growing)
            supply = stored + sum(plot.capacity for plot in growing) - self.goal
            service = 0
            if not self.pipeline and supply >= self.town.buffers.batch_input:
                service = self.town.buffers.batch_energy
            self.stage_shift(available, harvest, acts * content.costs['reap']['stamina'], service)
        elif phase >= crop.harvest[1] and stored:
            acts = ceil(min(stored, self.goal) / crop.seeds)
            self.stage_shift(available, content.year - phase, acts * content.costs['plant']['stamina'])
        if cutting and self.baked_at <= opening:
            for slot in self.essential:
                if available.pop(slot, None):
                    labor.take(1)
        return list(available)

    def resize(self, tick):
        """Buy one workspace at a time, keeping enough raw bins for the reserve."""
        town, content, granary = self.town, self.content, self.granary
        buffers = town.buffers
        if town.crossed(tick, content.season):
            self.served = town.flow.baked - self.last_baked
            self.last_baked = town.flow.baked
            self.saturated = False
            self.workspaces = len(granary.kitchens) + int(granary.draining is not None)
            if (self.served < (self.annual - self.recovery) * content.season / content.year
                    and town.labor.clock < buffers.lead and self.pipeline > town.budget):
                start, end = self.crop.harvest
                cover = buffers.lead + (len(self.lines) - 1) * content.period + end - start
                peak = (town.budget + town.growth) * cover / content.season
                self.workspaces = max(self.workspaces, ceil(peak / buffers.capacity))
        if self.workspaces <= len(granary.kitchens) and not granary.draining:
            return
        durable = (town.reserve - buffers.ready) / buffers.value[self.crop.item]
        bins = ceil((durable + self.seed_need) / granary.capacity)
        if not granary.draining and len(granary.bins) <= bins:
            self.annex = self.annex or self.world.annex()
            self.saturated = not self.annex
            return
        self.saturated = False
        if site := granary.convert():
            print(f'workspace t={tick} town={town.obs.number} site={site} count={len(granary.kitchens)} '
                  f'order={self.workspaces} baked={self.served} annual={self.annual} bins={len(granary.bins)}', flush=True)

    def processors(self, available, workers, first_due):
        """Replenish the meal buffer at the next dispatch, not the next harvest."""
        projects = []
        self.essential.clear()
        offers = self.town.roster.offers
        buffers = self.town.buffers
        tick = self.world.tick
        phase = self.world.phase()
        start, end = self.crop.harvest
        transit = (len(self.lines) - 1) * self.content.period
        gap = end - max(phase, start) if start - buffers.lead - transit <= phase < end else 0
        target = buffers.ready + self.town.budget * (gap + transit) / self.content.season
        if self.town.labor.after_birth >= 0 and self.town.net >= self.town.need:
            target += self.content.birth
        shortfall = target - self.granary.food(tick - 1)
        self.handoff.clear()
        season = self.content.season
        opening = (self.world.calendar_tick(tick) - 1) // season * season - self.world.calendar_offset
        if self.pipeline and self.baked_at <= opening:
            shortfall = max(shortfall, buffers.value[buffers.food])
            units = 1
            for item, recipe in reversed(self.content.chain):
                source, amount = recipe.inputs[0]
                units = ceil(units / recipe.output) * amount
                if source != self.crop.item and self.granary.quantity(source) < units:
                    self.handoff[source] = units
        orders = list(buffers.orders(self.lines, self.granary, self.bank, shortfall))
        due = {stage: batches for stage, _, batches in orders}
        deadline = tick + max(buffers.lead, ceil(self.town.labor.clock))
        first = {}
        if self.baked_at <= opening and self.pipeline:
            units = 1
            for stage, recipe, _ in orders:
                source, amount = recipe.inputs[0]
                batches = ceil(units / recipe.output)
                first[stage] = max(0, batches - stage.pending)
                due[stage] = max(due[stage], first[stage])
                units = max(0, batches * amount - self.granary.quantity(source))
        self.town.roster.schedule(workers, due, deadline, first, opening + season)
        for stage, recipe, batches in orders:
            size = stage.size(batches * recipe.output, batches, self.content.period)
            missing = [station for station in recipe.stations if station not in self.stations]
            projects.extend(missing)
            ready = [offer for offer in available.values() if offer.tools.issuperset(recipe.tools)]
            if first_due and size and not missing and not any(offer.local(tick) for offer in ready):
                for slot, assigned in self.assignments.items():
                    offer = offers[slot]
                    if assigned is self.reap and offer.local(tick) and offer.tools.issuperset(recipe.tools):
                        assigned.crew -= 1
                        self.town.labor.left += self.content.period
                        available[slot] = offer
                        ready.append(offer)
                        break
            if size:
                ready.sort(key=lambda offer: (bool(offer.steps), offer.busy_until > tick,
                                               offer.energy(tick) < recipe.cost,
                                               not recipe.tools and bool(offer.tools)))
            stage.tools = sum(offers[slot].tools.issuperset(recipe.tools) for slot in workers) if recipe.tools else 0
            stage.ready = 0 if missing else len(self.town.roster.calls[stage].hands)
            for tool in recipe.tools:
                item, _ = self.lines[stage]
                steady = ceil(self.targets[item] * self.content.day / (stage.rate * self.content.year))
                equipped = [offers[slot] for slot in workers if tool in offers[slot].tools]
                if self.offer_ticks and len(equipped) == 1:
                    self.essential.add(equipped[0].slot)
                if (len(equipped) < max(1, size)
                        or sum(offer.retire > tick + buffers.horizon for offer in equipped) < steady):
                    projects.append(self.content.recipes[tool][0])
            if not missing:
                self.allocate(available, stage, ready[:size])
        return projects

    def stage_shift(self, available, ticks, energy, service=0):
        """Reserve the first batch once, on a qualified shift after the cut."""
        for slot, offer in available.items():
            if energy <= 0:
                break
            kitchen = service if offer.tools.issuperset(self.tools) else 0
            self.shifts[slot] = (self.world.tick + ticks, min(self.content.energy, energy), kitchen)
            service -= kitchen
            energy -= self.content.energy

    def sow_plot(self, person, plot, seeds):
        self.reserved_seeds += seeds
        try:
            count = yield from fields.sow(self.world, person, plot, seeds, self.spring_end)
            if count:
                plot.seeds = count
                self.capacity += plot.capacity
                if not self.planted:
                    print(f'first_sow t={self.world.tick} town={self.town.obs.number} seeds={count} site={plot.pos}',
                          flush=True)
                self.planted += count
                self.town.obs.add('sown', 1)
                self.town.obs.add('seeds', count)
            return count
        finally:
            self.reserved_seeds -= seeds

    def cut_plot(self, person, plot):
        cut = yield from fields.reap(self.world, person, plot, self.close)
        if cut:
            self.town.obs.add('cut', cut)
            self.ripe += cut
            if not plot.harvested:
                self.harvest_capacity += plot.capacity
                plot.harvested = True
        return cut

    def construct(self, person):
        town, world = self.town, self.world
        if self.project == self.crop.item:
            if person.pack.count[self.crop.item]:
                return town.assignment(person, 'deposit', 'seed stock', jobs.deposit(world, person))
            if not self.granary.total:
                return town.fetch(person, self.crop.item, self.crop.seeds, 'bootstrap seed')
            return
        if self.project is None:
            return
        need = town.ingredient(person.pack, self.project)
        if isinstance(need, tuple):
            return town.fetch(person, *need, f'input for {self.project.name}')
        return town.assignment(person, 'setup', f'production needs {need.name}', self.finish(person, need))

    def finish(self, person, project):
        if project is self.content.storage:
            site = self.annex
            if (yield from jobs.build(self.world, person, project, site)):
                self.granary.bins[site] = Stock(self.content)
            self.annex = None
        elif project in self.content.builds.values():
            if (yield from jobs.build(self.world, person, project)):
                self.stations.add(project)
        else:
            yield from jobs.craft(self.world, person, project)
        if project == self.project:
            self.project = None

    def kitchen(self, person):
        """Fill open station shifts before lending a local hand to the wild district."""
        for stage, (_, recipe) in reversed(self.lines.items()):
            if stage.remaining and stage.pending < stage.crew and all(person.pack.count[tool] for tool in recipe.tools):
                return self.assign(person, stage)

    def assign(self, person, stage):
        world = self.world
        plot = None
        site = None
        if not stage.remaining:
            return
        if stage is self.sow:
            pos = world.farmland()
            if pos is None:
                return
            plot = Field(pos)
            units = min(stage.remaining, self.crop.seeds)
            task = self.sow_plot(person, plot, units)
        elif stage is self.tend:
            if not self.dry:
                return
            plot = self.dry.pop()
            units = 1
            task = fields.tend(world, person, plot)
        elif stage is self.reap or stage is self.haul:
            reaping = stage is self.reap
            candidates = (field for field in world.fields.values() if not field.busy and field.deferred <= world.tick
                          and (field.standing if reaping else field.cut))
            if not reaping and self.town.labor.raw:
                plot = min(candidates, key=lambda field: distance(world.home, field.pos), default=None)
            else:
                plot = next(candidates, None)
            if not plot:
                return
            if reaping:
                far = next(field for field in reversed(world.fields.values())
                           if field.standing and not field.busy and field.deferred <= world.tick)
                if distance(world.home, far.pos) > self.content.reach and self.can_return(person, far, stage, far.standing):
                    plot = far
            units = plot.standing if reaping else min(plot.cut, self.load)
            task = self.cut_plot(person, plot) if reaping else fields.haul(world, person, plot)
        else:
            if stage.pending >= stage.crew:
                return
            _, recipe = self.lines[stage]
            units = recipe.output
            site = next(iter(stage.orders))
            stage.orders[site] -= 1
            if not stage.orders[site]:
                del stage.orders[site]
            task = fields.process(world, person, recipe, site)
        if plot and not self.can_return(person, plot, stage, units):
            return self.town.assignment(person, 'stage', f'recharge for {stage.name} at {plot.pos}',
                                        jobs.standby(world, person, self.town.next_plan))
        price = ''
        if plot:
            actions = ceil(units / self.crop.cut) if stage is self.reap else 1
            action = {self.sow: 'plant', self.reap: 'reap', self.haul: 'carry_cut', self.tend: 'tend'}[stage]
            work = actions * self.content.costs[action]['stamina']
            weight = self.content.weight[self.crop.item]
            outbound = units * weight if stage is self.sow else 0
            cargo = min(units, self.load) * weight if stage in (self.reap, self.haul) else 0
            trip = trips.quote(person, plot.pos, work, outbound=outbound, cargo=cargo, actions=actions)
            contracted = distance(world.home, plot.pos) <= world.radius
            if stage is self.sow:
                output = units * (self.crop.capacity - 1)
            elif stage is self.tend:
                _, approach = trips.crossing(world, person.pos, plot.pos, self.content.walk_ticks)
                output = tend_gain(self.content, plot, world.tick, world.tick + approach + actions,
                                   world.calendar_offset)
            else:
                output = units
            gain = output * self.town.buffers.value[self.crop.item]
            price = f' price={"plan" if contracted else "trip"} delta={output:.4f} nutrition={gain:.1f}'
            negative = not contracted and gain < trip.debit
            if negative and stage in (self.reap, self.haul):
                plot.deferred = self.town.next_plan
            if negative or not self.town.roster.allows(person, trip):
                reason = f'debit={trip.debit:.0f}' if negative else 'roster unavailable'
                why = f'{stage.name} back={trip.back} {reason}{price}'
                return self.town.assignment(person, 'stage', why,
                                            jobs.standby(world, person, self.town.next_plan))
            self.town.roster.commit(person, trip)
        if stage is self.sow:
            world.fields[plot.pos] = plot
        why = f'{units} of {stage.remaining} at {plot.pos if plot else site or world.home}'
        stage.remaining = max(0, stage.remaining - units)
        return self.town.assignment(person, stage.name, why + price, stage.work(world, person, task, plot, site))

    def can_return(self, person, plot, stage, units):
        """Beyond meal reach, allow a round trip plus handling, not two walks."""
        steps = distance(self.world.home, plot.pos)
        if steps <= self.content.reach and stage is not self.tend:
            return True
        approach = steps * self.world.stride_cost
        if stage is self.reap and person.food < self.content.hungry:
            approach = max(approach, plot.approach_cost)
        travel = 2 * approach
        action = {self.sow: 'plant', self.reap: 'reap', self.haul: 'carry_cut', self.tend: 'tend'}[stage]
        handling = self.content.costs[action]['stamina']
        reserve = 0
        if stage is self.tend or (stage is self.haul and not self.town.labor.raw):
            reserve = stage.ticks(units) * self.content.rest
        return person.energy >= min(self.content.energy, travel + max(handling, reserve))
