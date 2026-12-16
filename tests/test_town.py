"""Exercise town plans against a small subset of the training catalog."""

from contextlib import redirect_stdout
import io
import json
from math import ceil, inf, isclose, log
from pathlib import Path
import unittest

from governor.content import ADULT, CHILD_BAND, RETIRE, Content
from governor.jobs import deposit
from governor.jobs.fields import process, refill
from governor.main import Governor, Observer, Town
from governor.obs import decision_log
from governor.town import trips
from governor.town.buffers import Buffers
from governor.town.farm import tend_gain
from governor.town.founding import Expedition, blocked, reinforce, volunteers
from governor.world import Coverage, Field, Stock, World, distance, square
from governor.world.stock import STORE_SLOTS


def catalog():
    return Content(json.loads(Path(__file__).with_name('catalog.json').read_text()))


class TownTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.content = catalog()

    def test_recipe_change_and_keeping_time(self):
        data = self.content.data
        middle, mill = self.content.chain[0]
        food, oven = self.content.chain[-1]
        for recipe in data['recipes']:
            if recipe['name'] == mill.name:
                recipe.update(name='renamed', output_qty=7)
            if recipe['name'] == oven.name:
                recipe['materials'][0] = dict(tag='invented', count=15)
        for row in data['items']:
            if row['id'] == middle:
                row['tags'].append('invented')
                row['half_life_minutes'] *= 10
        content = Content(data)
        self.assertEqual(content.chain[0][1].name, 'renamed')
        self.assertEqual(content.chain[1][1].inputs, ((middle, 15),))
        town = Governor(content, Observer(io.StringIO())).town
        buffers = town.buffers
        self.assertEqual(buffers.batch_input, 3 * mill.inputs[0][1])
        self.assertEqual(buffers.hold, middle)
        buffers.price(oven.output * content.food[food], town.farm.lines)
        self.assertEqual(buffers.lead, content.period + ceil(oven.cost / content.rest))
        content.life[food] = inf
        self.assertEqual(Buffers(content, content.year).hold, food)
        stock = Stock(content)
        stock.put(food, 5, 0, 'low')
        stock.put(food, 7, 100, 'high')
        stock.reconcile([dict(key=content.names[food], qty=7)], 125)
        self.assertEqual([stack.born for stack in stock.stacks], [100])
        stock.reconcile([], 150)
        self.assertFalse(stock.food(150))

    def test_first_harvest_and_reserve(self):
        content = self.content
        gov = Governor(content, Observer(io.StringIO()))
        world, town = gov.world, gov.town
        farm, buffers = town.farm, town.buffers
        world.home = (0, 0)
        world.built = True
        world.tick = 1
        gov.people.register(1, world.home, 0, founder=True)
        town.plan(1)
        self.assertEqual(buffers.hold, content.crop.item)
        self.assertEqual(buffers.lead, 2 * content.period + ceil(buffers.batch_energy / content.rest))
        loss = (town.reserve - buffers.ready) / content.life[buffers.hold] + buffers.ready / content.life[buffers.food]
        self.assertAlmostEqual(town.upkeep, log(2) * content.season * loss)
        site = (1, 0)
        world.tiles[site] = min(content.crop.terrain)
        self.assertEqual(world.annex(), site)
        world.granary.bins[site] = Stock(content)
        self.assertIsNone(world.annex())
        plot = Field((0, 1), seeds=40, standing=75, cut=3, busy=True)
        world.fields[plot.pos] = plot
        farm.goal, farm.reserved_seeds = 100, 20
        self.assertEqual(farm.inventory(1)[3], 40)
        farm.inventory(content.crop.harvest[1])
        self.assertEqual((town.obs.flows['lost'], plot.cut), (75, 3))

    def test_founding_gate_and_local_meals(self):
        content = self.content
        gov = Governor(content, Observer(io.StringIO()))
        world, town = gov.world, gov.town
        world.home = (0, 0)
        world.plots = [(1, 0)]
        world.fields = {pos: Field(pos) for pos in world.plots}
        town.farm.sow.remaining = 1
        town.need = town.net = 1
        self.assertFalse(blocked(town))
        town.net = 0
        self.assertTrue(blocked(town))
        town.parent = 0
        self.assertFalse(blocked(town))
        town.parent = None
        world.fields.clear()
        self.assertFalse(blocked(town))
        daughter = Town(world.district((50, 0)), gov.people, Observer(io.StringIO(), 2))
        gov.towns.append(daughter)
        gov.frame(dict(type='puppet_registered', puppet_id=1, data=dict(x=0, y=0)))
        gov.parents[1] = daughter
        gov.newborn(1)
        food = town.buffers.food
        daughter.world.store.put(food, 1, 1)
        meal = {'from': 'store', 'item': content.names[food], 'qty': 1, 'food': content.food[food]}
        gov.events(dict(tick=2, puppets=[dict(type='meal', puppet_id=1, data=meal)]))
        self.assertEqual((daughter.flow.meals, town.flow.meals), (content.food[food], 0))
        self.assertIsNot(daughter.world.granary, world.granary)
        self.assertIs(daughter.world.tiles, world.tiles)

    def test_kitchen_pulls(self):
        content = self.content
        gov = Governor(content, Observer(io.StringIO()))
        world, town, farm = gov.world, gov.town, gov.town.farm
        granary = world.granary
        world.tick = 1
        world.home = (0, 0)
        world.built = True
        crew = [gov.people.register(slot, world.home, 0, founder=True) for slot in range(3)]
        worker = crew[0]
        raw = granary.item
        name = content.names[raw]
        middle, mill = content.chain[0]
        food, finish = content.chain[-1]
        quantity = finish.output
        value = quantity * content.food[food]
        worker.pack.put(mill.tools[0], 1, 0)
        farm.stations.update(finish.stations)
        town.plan(world.tick)
        site = (1, 0)
        bin_stock = granary.bins[site] = Stock(content)
        bank = farm.bank
        bin_stock.put(raw, bank, 0)

        def orders(shortfall):
            return [count for stage, recipe, count in town.buffers.orders(farm.lines, granary, bank, shortfall)]

        self.assertTrue(orders(value) == [0, 0] and not granary.limit)
        worker.pack.put(raw, quantity, 1)
        job = deposit(world, worker)
        self.assertEqual(next(job), ('store', f'{name} {quantity} @1,0'))
        self.assertEqual(granary.incoming[site], quantity)

        def result(action, pos, qty):
            diff = {'inv_remove' if action == 'store' else 'inv_add': [dict(key=name, qty=quantity)]}
            data = dict(container=dict(x=pos[0], y=pos[1]), items=[dict(key=name, qty=qty)])
            gov.inventory(worker, action, diff, data, world.tick)
        result('store', site, bank+quantity)
        job.close()
        self.assertTrue(not granary.incoming.total() and farm.convertible() == value)
        self.assertTrue(orders(0) == [0, 0] and not granary.limit)
        self.assertTrue(orders(value*10) == [0, 2] and granary.limit == quantity)
        jobs = [process(world, person, mill) for person in crew[:2]]
        for job in jobs:
            self.assertEqual(next(job), ('retrieve', f'{name} {mill.inputs[0][1]} @1,0'))
        self.assertTrue(granary.space == 0 and granary.outgoing[site] == quantity)
        self.assertFalse(list(process(world, crew[2], mill)))
        for job in jobs:
            job.close()
        self.assertTrue(granary.space == quantity and not granary.outgoing.total() and not granary.transfers)
        job = refill(world, worker, quantity)
        next(job)
        result('retrieve', site, bank)
        self.assertEqual(job.send({'ok': True}), ('store', f'{name} {quantity}'))
        result('store', world.home, quantity)
        job.close()
        self.assertTrue(town.flow.crop == value and gov.obs.totals['hauled'] == gov.obs.totals['moved'] == quantity)
        self.assertTrue(farm.convertible() == value and orders(1) == [0, 2] and granary.space == 0)
        grinder, baker = farm.lines
        grinder.pending = 1
        self.assertEqual(orders(1), [0, 1])
        grinder.pending = 0
        world.store.put(middle, mill.output, 1)
        self.assertTrue(orders(1) == [0, 1] and granary.limit == mill.inputs[0][1])
        world.store.put(middle, mill.output, 1)
        self.assertTrue(orders(value) == [1, 0] and granary.limit == 0)
        baker.pending = 1
        self.assertEqual(orders(value), [0, 0])
        baker.pending = 0
        bin_stock.put(raw, granary.room, 1)
        self.assertFalse(granary.room)
        orders(value*1000)
        self.assertTrue(0 < granary.limit < STORE_SLOTS*granary.stack)
        worker.pack.put(raw, quantity, 1)
        self.assertTrue(not list(deposit(world, worker)) and not granary.incoming.total())
        job = refill(world, worker, quantity)
        self.assertEqual(next(job), ('store', f'{name} {quantity}'))
        job.close()
        self.assertFalse(granary.incoming.total())
        for index in range(STORE_SLOTS-3):
            world.store.put(food, content.stack[food], 1)
        self.assertTrue(orders(value*1000) == [0, 0] and granary.limit == 0)
        with redirect_stdout(io.StringIO()) as capture:
            gov.obs.report(town, content.season)
        self.assertTrue(capture.getvalue().count('ALARM ') == 1 and gov.obs.since == content.season)
        gov.obs.strict = True
        with self.assertRaisesRegex(RuntimeError, 'no meals baked'), redirect_stdout(io.StringIO()) as capture:
            gov.obs.report(town, 2 * content.season)
        self.assertIn('stalled=1', capture.getvalue())
        self.assertIn('timing ', capture.getvalue())
        stream = io.StringIO()
        with decision_log(stream) as log:
            print('one', file=log)
            log.flush()
            print('two', file=log)
        self.assertEqual(stream.getvalue(), 'one\ntwo\n')
        farm.annex = None
        farm.granary.bins[site] = Stock(content)
        farm.granary.bins[site].put(raw, content.crop.seeds, 0)
        world.tick = content.season + 1
        worker.born = world.tick - RETIRE * content.year + content.season
        town.plan(world.tick)
        self.assertTrue(farm.project == content.recipes[mill.tools[0]][0] and farm.builder in (1, 2))
        crew[farm.builder].pack.put(mill.tools[0], 1, world.tick)
        town.plan(world.tick)
        self.assertIsNone(farm.project)

    def test_expedition_and_staffing(self):
        content = self.content
        gov = Governor(content, Observer(io.StringIO()))
        world, town, people = gov.world, gov.town, gov.people
        world.tick = 1
        world.home = (0, 0)
        world.built = True
        world.cache_pos = (4, 0)
        world.tiles[(5, 0)] = min(content.land)
        crew = [people.register(number, world.home, 0) for number in range(3)]
        food = content.staple
        world.store.put(food, 5, 0)
        world.cache.put(food, 2, 0)
        trip = town.expedition = Expedition(town, (50, 0), crew, {}, 2, 250)
        load = trip.supply(crew[0])
        self.assertEqual(next(load), ('retrieve', f'{content.names[food]} 5'))
        self.assertTrue(trip.incoming == trip.reserved == 5)
        self.assertIsNone(trip.supply(crew[1]))
        load.close()
        self.assertTrue(not trip.incoming and not trip.reserved)
        world.store.take(food, 5, 0)
        world.observe(dict(id=1, type='appeared', entity='resource', name=content.names[food],
                           data=dict(x=8, y=0, stock=1)), 1)
        self.assertIsNone(trip.supply(crew[1]))
        world.nodes[1].qty = 5
        load = trip.supply(crew[1])
        self.assertEqual(next(load)[0], 'goto')
        self.assertTrue(trip.incoming == 5 and not trip.reserved)
        self.assertIsNone(trip.supply(crew[2]))
        load.close()
        self.assertTrue(not world.claimed and not trip.incoming)

        town.expedition = None
        for edge in range(1, RETIRE + 1):
            people.register(edge + len(crew), world.home, edge * content.year)
        for tick in (RETIRE * content.year, RETIRE * content.year + 1, (RETIRE + 1) * content.year - 1):
            ages = [person.age(tick) for person in town.members.values()]
            slots = town.roster.price(tick, CHILD_BAND)
            self.assertEqual(slots, [person.slot for person in town.members.values() if person.worker(tick)])
            delay = min((person.born + ADULT * content.year - tick for person in town.members.values()
                         if person.age(tick) < ADULT), default=ADULT * content.year)
            self.assertEqual(town.continuing,
                             sum(person.worker(tick) and person.age(tick + delay) <= RETIRE
                                          for person in town.members.values()))
            retirements = [person.born + RETIRE * content.year for person in town.members.values()]
            dates = [tick] + [date for date in retirements if tick < date < tick + ADULT * content.year]
            self.assertEqual(town.minimum,
                             min(sum(person.worker(date) for person in town.members.values()) for date in dates))
            self.assertTrue(isclose(town.rate, sum(map(content.consumption, ages))))
            for horizon, rate in ((delay, town.bridge_rate), (CHILD_BAND * content.year, town.added_rate + town.rate)):
                projected = content.consumption(horizon / content.year) + sum(
                    content.consumption(person.age(tick + horizon if person.age(tick) < ADULT else tick))
                    for person in town.members.values())
                self.assertTrue(isclose(rate, projected), (tick, horizon, rate, projected))

        world = World(content)
        world.home = (100, 100)
        soil = min(content.crop.terrain)
        world.terrain(dict(x=100, y=100, tiles=[[soil]]))
        world.terrain(dict(x=150, y=100, tiles=[[soil] * 8]))
        plots = 2
        center = world.settlement([world], plots, content.reach)
        old = set(world.field_sites()) | {world.home}

        def viable(tile):
            return (world.tiles.get(tile) in content.land and
                    sum(spot != tile and world.arable(spot) for spot in square(tile, content.reach)) >= plots and
                    min(distance(tile, spot) for spot in old) > world.radius)
        self.assertTrue(viable(center))
        self.assertFalse(any(viable(tile) for tile in square(world.home, distance(world.home, center) - 1)))

        world.stone = world.home
        district = world.district(center)
        district.built = True
        district.tick = 1
        district.plots = list(district.field_sites())
        daughter = Town(district, people, Observer(io.StringIO(), 2))
        workers = [people.register(100 + index, center, 0, founder=True, town=daughter) for index in range(3)]
        tool = next(iter(daughter.farm.tools))
        workers[0].pack.put(tool, 1, 0)
        daughter.plan(1)
        self.assertEqual(daughter.farm.essential, {workers[0].slot})
        self.assertTrue(daughter.farm.offer_ticks and 0 < daughter.farm.support < daughter.farm.firm)
        district.plots = sorted(district.plots, key=lambda spot: distance(center, spot))
        daughter.plan(1)
        farm = daughter.farm
        farm.seed_need = 2 * content.crop.seeds
        farm.bridge = farm.seed_need + 1
        travel = farm.extra_travel(200)
        sites = district.plots[:]
        district.plots.clear()
        self.assertTrue(travel > 0 and farm.extra_travel(200) == travel)
        district.plots = sites

        workers[1].pack.put(tool, 1, 1)
        district.tick = 2
        district.plots = district.plots[:1]
        daughter.plan(2)
        self.assertTrue(not daughter.farm.essential and daughter.farm.support == content.crop.seeds)

        farm = daughter.farm
        district.tick = content.season - 1
        farm.stations.update(content.chain[-1][1].stations)
        farm.pipeline = daughter.budget * 2
        mill, bake = farm.lines
        flour, qty = content.chain[-1][1].inputs[0]
        district.store.put(flour, qty, district.tick)
        offers = daughter.roster.offers
        home, away = workers[0].slot, workers[1].slot
        offers[away].busy_until = content.season + 1
        offers[home].busy_until = district.tick
        farm.reap.crew = 1
        farm.assignments = {home: farm.reap}
        farm.processors({away: offers[away]}, [home, away], True)
        self.assertTrue(farm.assignments[home] is bake and not farm.reap.crew)

        trip_steps = 13
        test_plot = Field((center[0]+trip_steps, center[1]))
        workers[0].energy = 2*trip_steps*district.stride_cost + content.costs['plant']['stamina']
        farm.sow.rate /= 4
        self.assertTrue(farm.can_return(workers[0], test_plot, farm.sow, content.crop.seeds))
        workers[0].energy -= 1
        self.assertFalse(farm.can_return(workers[0], test_plot, farm.sow, content.crop.seeds))

        district.cache.put(food, 5, district.tick - 23*content.year)
        district.tick += 1
        daughter.plan(district.tick)
        self.assertFalse(district.cache.count[food])
        district.cache.put(food, 3, district.tick - 23*content.year)
        daughter.expedition = Expedition(daughter, (50, 0), {}, {}, 2, 250)
        district.tick += 1
        daughter.plan(district.tick)
        self.assertTrue(daughter.expedition.opening == daughter.expedition.expired == 3)

    def test_labor_budget(self):
        content = self.content
        gov = Governor(content, Observer(io.StringIO()))
        town, world = gov.town, gov.world
        farm, labor = town.farm, town.labor
        world.tick = 1
        world.home = world.stone = (0, 0)
        world.built = True
        world.plots = [(step, 0) for step in range(1, 40)]
        hands = [gov.people.register(index+1, world.home, 0, founder=True) for index in range(6)]
        mill, oven = farm.lines
        meal, bake = content.chain[-1]
        flour, amount = bake.inputs[0]
        raw = content.crop.item
        value = content.food[meal]
        annex = Stock(content)
        world.granary.bins[(0, 1)] = annex
        for person in hands:
            for tool in farm.tools:
                person.pack.put(tool, 1, 0)
        farm.stations.update(bake.stations)
        town.plan(world.tick)
        ticks = labor.price_per_seed
        self.assertTrue(isclose(labor.child*ADULT, sum(content.consumption(age)*content.year for age in range(ADULT))
                       * town.flow.meal_cost * farm.seed_need*ticks/farm.annual))
        labor.price(len(hands), ticks)
        balance, free = labor.after_birth, labor.left
        self.assertFalse(labor.commission(len(hands)+1))
        self.assertTrue(labor.commission(1))
        self.assertTrue(labor.left == free-content.period and isclose(balance-labor.after_birth, content.year))

        def quote():
            labor.price(len(hands), ticks)
            town.buffers.ready = bake.output * value
            labor.pull(0, 683, 5000, [], False)

        farm.bank = 384
        annex.put(raw, farm.bank+11, 0)
        farm.haul.rate = 2.10
        quote()
        self.assertTrue(labor.raw == 15 and farm.haul in labor.priority)
        self.assertTrue(not labor.priority.get(oven) and labor.schedule(farm.sow, 6) == 5)
        self.assertTrue(labor.schedule(farm.haul, 6) == 1 and not labor.left)
        far = Field((20, 0), cut=117)
        near = Field((1, 0), cut=123)
        world.fields = {field.pos: field for field in (far, near)}
        farm.haul.remaining = 240
        task = farm.assign(hands[0], farm.haul)
        self.assertEqual(next(task), ('goto', '1,0'))
        task.close()
        self.assertFalse(near.busy)
        annex.put(raw, 15, 0)
        quote()
        self.assertTrue(labor.raw == 0 and set(labor.priority) == {mill} and isclose(labor.work, mill.ticks(amount)))
        world.store.put(flour, amount, 0)
        quote()
        self.assertTrue(labor.raw == 0 and set(labor.priority) == {oven} and isclose(labor.work, oven.ticks(bake.output)))

        reaper = hands[0]
        reaper.food = 3413
        reaper.energy = 622
        route = Field((34, 26))
        self.assertTrue(farm.can_return(reaper, route, farm.reap, 53))
        route.approach_cost = 404
        self.assertFalse(farm.can_return(reaper, route, farm.reap, 53))
        reaper.energy = 2*route.approach_cost + content.costs['reap']['stamina']
        self.assertTrue(farm.can_return(reaper, route, farm.reap, 53))

    def test_workspaces(self):
        content = self.content
        gov = Governor(content, Observer(io.StringIO()))
        world, town, people = gov.world, gov.town, gov.people
        granary, farm = world.granary, town.farm
        home, site, raw_site = (20, 20), (20, 21), (20, 19)
        world.home = world.stone = home
        world.built = True
        world.tick = 1
        world.plots = [(step, 20) for step in range(21, 60)]
        hands = [people.register(index+1, home, 0, founder=True) for index in range(4)]
        town.plan(world.tick)
        middle, grind = content.chain[0]
        food, bake = content.chain[-1]
        value = content.food[food] * bake.output
        raw = content.crop.item
        first = granary.bins[site] = Stock(content)
        second = granary.bins[raw_site] = Stock(content)
        second.put(raw, 400, 0)
        first.put(raw, 10, 0)
        self.assertTrue(not granary.convert() and granary.source() == (10, site))
        self.assertEqual(granary.destination(5), raw_site)
        first.take(raw, 10, 1)
        granary.incoming[site] = 3
        self.assertFalse(granary.convert())
        granary.incoming[site] = 0
        self.assertTrue(granary.convert() == site and site not in granary.bins)
        self.assertTrue(granary.kitchens[site] is first)

        def orders(bank):
            return [count for stage, recipe, count in town.buffers.orders(farm.lines, granary, bank, value*2)]

        mill, oven = farm.lines
        self.assertEqual(orders(400-grind.inputs[0][1]), [0, 1])
        self.assertEqual(orders(0), [0, 4])
        first.put(middle, bake.inputs[0][1], 1)
        self.assertEqual(orders(0), [1, 2])
        self.assertTrue(oven.orders == {site: 1} and mill.orders == {None: 2})
        task = oven.work(world, hands[0], process(world, hands[0], bake, site), site=site)
        self.assertEqual(next(task), ('craft', bake.name+' @20,21'))
        self.assertEqual(orders(0), [0, 2])
        gov.inventory(hands[0], 'craft', {}, dict(from_store=True, materials={content.names[middle]: bake.inputs[0][1]},
                      item_id=food, qty=bake.output), 1)
        task.close()
        self.assertTrue(not granary.using and not oven.pending and not oven.pending_at.total())
        self.assertTrue(granary.food(1) == value and not world.store.food(1))
        self.assertEqual(granary.best(1), (content.food[food], food, site))
        gov.events(dict(tick=2, puppets=[dict(puppet_id=hands[0].ident, type='meal',
                   data={'from': 'store', 'item': content.names[food], 'qty': 1, 'food': content.food[food],
                         'chest': {'x': 20, 'y': 21}})]))
        self.assertTrue(first.count[food] == bake.output-1 and not world.store.pending_meals.total())
        self.assertEqual(orders(0), [0, 4])
        tasks = [process(world, person, grind, site) for person in hands]
        for task in tasks[:2]:
            self.assertEqual(next(task)[0], 'retrieve')
        self.assertTrue(not list(tasks[2]) and granary.intake(site) == 0 and granary.intake(None) > 0)
        for task in tasks:task.close()
        self.assertTrue(not granary.transfers and not granary.incoming.total() and not granary.outgoing.total())

        town.net = -1
        town.labor.clock = 0
        farm.annual = 4 * town.buffers.capacity * len(granary.kitchens)
        farm.pipeline = 2 * farm.annual
        town.budget = farm.annual / 4
        town.reserve = farm.annual
        farm.sow.remaining = 0
        farm.resize(1)
        self.assertTrue(farm.workspaces > len(granary.kitchens) and farm.saturated and blocked(town))
        town.net = town.need
        self.assertFalse(blocked(town))
        town.net = -1
        town.flow.baked += farm.annual
        farm.resize(1+content.season)
        self.assertTrue(not farm.saturated and not blocked(town))

        gov = Governor(content, Observer(io.StringIO()))
        world, town, people = gov.world, gov.town, gov.people
        world.home = world.stone = home
        world.built = True
        world.tick = content.season - content.period + 1
        world.plots = [(step, 20) for step in range(21, 60)]
        porter = people.register(1, home, 0, founder=True)
        bin_stock = world.granary.bins[site] = Stock(content)
        town.plan(world.tick)
        self.assertTrue(town.farm.awaiting_crop)
        close = content.season+1
        self.assertEqual(town.next_plan, close)

        def deliver(tick, qty):
            change = dict(key=content.names[raw], qty=qty)
            porter.pack.put(raw, qty, tick)
            gov.inventory(porter, 'store', dict(inv_remove=[change]), dict(container=dict(x=site[0], y=site[1])), tick)
        deliver(world.tick, town.farm.bank)
        self.assertTrue(town.next_plan == close and town.farm.awaiting_crop)
        deliver(world.tick+1, (int(town.budget/value)+1)*bake.output)
        self.assertTrue(town.next_plan == world.tick+2 and not town.farm.awaiting_crop)
        deliver(world.tick+2, 1)
        self.assertEqual(town.next_plan, world.tick+2)

    def test_reserve(self):
        content = self.content
        gov = Governor(content, Observer(io.StringIO()))
        world, town, people = gov.world, gov.town, gov.people
        farm, labor, flow = town.farm, town.labor, town.flow
        world.tick = 1
        world.home = world.stone = (20, 20)
        world.built = True
        world.tiles.update(dict.fromkeys(square(world.home, world.radius+1), min(content.crop.terrain)))
        world.plots = [(step, 20) for step in range(21, 60)]
        hands = [people.register(index+1, world.home, 0, founder=True) for index in range(4)]
        town.plan(world.tick)
        site = (20, 21)
        other = world.granary.kitchens[site] = Stock(content)
        item = town.buffers.food
        value = content.food[item]
        for stock in (world.store, other, hands[0].pack):
            stock.put(item, 1, 1)
        for source, location in [('pack', None), ('store', world.home), ('store', site)]:
            data = {'from': source, 'item': content.names[item], 'qty': 1, 'food': value}
            if location:
                data['chest'] = dict(x=location[0], y=location[1])
            gov.events(dict(tick=2, puppets=[dict(puppet_id=hands[0].ident, type='meal', data=data)]))
        self.assertTrue(flow.meals == 3*value and flow.annex_meals == value)
        flow.measure(2, 0)
        self.assertTrue(isclose(flow.annex_draw, value*content.season/content.year))

        world.tick = content.year+1
        town.plan(world.tick)
        debt = sum(farm.gaps)/len(farm.gaps)
        horizon = town.reserve*content.season/flow.annex_draw
        self.assertTrue(farm.recovery == ceil(debt*content.year/horizon) > 0)
        base = ceil(content.year*(town.budget+town.growth+town.upkeep)/content.season)
        self.assertEqual(farm.annual, base+farm.recovery)
        ordered = farm.recovery
        world.tick += content.season
        town.plan(world.tick)
        self.assertEqual(farm.recovery, ordered)

        flow.annex_draw = town.budget/2
        raw = town.buffers.value[farm.crop.item]
        drain = town.budget/content.season
        farm.pipeline = 0
        waiting = 10*farm.load
        stored = town.target + drain*content.period - 5*farm.load*raw
        town.target += max(0, town.buffers.ready-stored)
        stored = max(town.buffers.ready, stored)
        labor.price(len(hands), labor.price_per_seed)
        labor.pull(stored, waiting, waiting, [], False)
        self.assertTrue(labor.raw == 0 and labor.receipts == ceil(2.5*farm.load))
        farm.haul.rate = farm.load*content.day/content.period
        self.assertEqual(labor.haul_crew(waiting, 10, 10, content.year), 3)
        farm.haul.rate *= 2
        self.assertEqual(labor.haul_crew(waiting, 10, 10, content.year), 2)
        self.assertEqual(labor.haul_crew(waiting, 1, 10, content.year), 1)
        labor.pull(stored, waiting, 0, [], False)
        self.assertTrue(labor.receipts == 0 and not labor.haul_crew(waiting, 10, 0, content.year))
        labor.pull(stored, waiting, farm.load, [], False)
        self.assertTrue(labor.receipts == farm.load and labor.haul_crew(waiting, 10, 1, content.year) == 1)
        self.assertEqual(farm.haul.remaining, farm.load)
        labor.pull(town.target+drain*content.period, waiting, waiting, [], False)
        self.assertTrue(labor.receipts == 0 and labor.haul_crew(waiting, 10, 10, content.year) == 1)

        def patch(ident, steps):
            world.observe(dict(id=ident, type='appeared', entity='resource', name=content.names[content.staple],
                               data=dict(x=world.home[0]+steps, y=world.home[1], stock=5)), world.tick)

        def request(person):
            task = town.provision(person, 0, False)
            task.close()
            return town.obs.stream.getvalue().splitlines()[-1].split(' job=')[1].split()[0]

        patch(10, world.radius+1)
        farm.essential = {hands[0].slot}
        self.assertTrue(request(hands[0]) == 'stage' and request(hands[1]) == 'gather')
        patch(11, world.radius)
        self.assertEqual(request(hands[0]), 'gather')

    def test_qualified_returns(self):
        content = self.content
        gov = Governor(content, Observer(io.StringIO()))
        world, town, people = gov.world, gov.town, gov.people
        world.tick = 1
        world.home = world.stone = (100, 100)
        world.built = True
        world.tiles.update(dict.fromkeys(square(world.home, 60), min(content.crop.terrain)))
        hands = [people.register(index+1, world.home, 0, founder=True) for index in range(3)]
        farm = town.farm
        mill, oven = farm.lines
        meal, recipe = content.chain[-1]
        farm.stations.update(recipe.stations)
        tool, = farm.tools
        first, second, baker = hands
        for hand in (first, second):
            hand.pack.put(tool, 1, 0)
        town.plan(world.tick)
        roster = town.roster
        workers = list(town.members)
        roster.schedule(workers, {mill: 2, oven: 1}, world.tick+content.period)
        target = (140, 100)
        trip = trips.quote(first, target)
        self.assertTrue(trip.back > world.tick + content.period)
        self.assertTrue(roster.allows(first, trip))
        roster.commit(first, trip)
        self.assertEqual(set(roster.calls[mill].hands), {second.slot})
        self.assertFalse(roster.allows(second, trip))
        self.assertFalse(roster.allows(second, trip, birth=True))
        self.assertTrue(roster.allows(second, trips.quote(second, (101, 100))))
        self.assertTrue(roster.allows(baker, trip, birth=True))
        self.assertFalse(roster.relief(second.slot))
        people.remove(second)
        self.assertFalse(roster.calls[mill].hands)

        world.crossings[world.home, target] = 900, 240
        world.crossings[target, world.home] = 920, 260
        observed = trips.quote(first, target)
        self.assertTrue(observed.debit > trip.debit and observed.back > trip.back)
        first.food = content.hungry-1
        first.energy = 0
        hungry = trips.quote(first, target)
        self.assertTrue(hungry.debit > observed.debit and hungry.back > observed.back)
        first.energy = content.energy
        first.food = content.full
        first.pos = target
        first.trip = None
        roster.update(first)
        self.assertTrue(first.trip.back > world.tick)
        first.pos = world.home
        first.trip = None
        roster.update(first)
        roster.schedule([first.slot, baker.slot], {mill: 0, oven: 0}, world.tick+content.year)
        patch = (143, 100)
        for tile in square(patch, 3):
            if tile != target:
                world.blocked.add(tile)
        world.observe(dict(id=9, type='appeared', entity='resource', name=content.names[content.staple],
                           data=dict(x=143, y=100, stock=1)), world.tick)
        self.assertFalse(town.source(first, {content.staple}))
        world.crossings.clear()
        world.nodes[9].qty = 5
        self.assertTrue(town.source(first, {content.staple}) is world.nodes[9])

        first.destination = target
        first.trip = trips.quote(first, target, work=60)
        first.trip.material = True
        roster.update(first)
        self.assertTrue(first.trip.material)
        self.assertFalse(trips.confirm(first, dict(path_tiles=110, eta_ticks=275)))
        self.assertEqual(world.crossings[world.home, target], (110*world.stride_cost, 275))

        center = (1, -5)
        points = [((2, -4), 4), ((-24, -2), 19), ((9, 3), 6), ((1, -7), 0), ((1, 10), 20)]
        coverage = Coverage(center, 7)
        for tile, radius in points:
            coverage.add(tile, radius)
        coverage.count()
        for site in square(center, 7):
            self.assertEqual(coverage[site], sum(distance(tile, site) <= radius for tile, radius in points))

    def test_lineage(self):
        content = self.content
        gov = Governor(content, Observer(io.StringIO()))
        world, town, people = gov.world, gov.town, gov.people
        world.home = world.stone = (100, 100)
        world.cache_pos = (108, 100)
        world.tiles.update(dict.fromkeys(square(world.home, 80), min(content.crop.terrain)))
        world.built = True
        plot = Field(world.home, seeds=40, standing=100, capacity=160)
        close = content.crop.harvest[0]
        early = tend_gain(content, plot, close-content.tending, close-content.tending)
        late = tend_gain(content, plot, close-content.tending, close-1)
        self.assertTrue(0 < late < early < plot.capacity - plot.standing)
        self.assertFalse(tend_gain(content, plot, close-content.tending, close))

        year = content.year
        tick = world.tick = RETIRE*year+1
        ages = (RETIRE-1, ADULT+3, ADULT+2, ADULT+1, ADULT, ADULT-1)
        hands = [people.register(index+1, world.home, tick-age*year) for index, age in enumerate(ages)]
        tool, = town.farm.tools
        hands[0].pack.put(tool, 1, 1)
        for person in hands:
            person.standby = True
        town.plan(tick)
        town.crew.clear()
        town.farm.assignments.clear()
        town.builder = None
        self.assertEqual(list(volunteers(town)), hands[4: 0: -1])
        workers = [person.slot for person in hands[:-1]]
        plan = town.lineage
        town.labor.required = len(workers)
        plan.plan(tick, workers)
        self.assertTrue(plan.minimum == len(workers) and plan.due == tick+year and plan.tools == (tool,))
        hands[2].pack.put(tool, 1, 1)
        town.roster.update(hands[2])
        plan.plan(tick, workers)
        self.assertTrue(plan.due == inf and not plan.can_spare(hands[4]))
        town.labor.required -= 1
        plan.plan(tick, workers)
        self.assertTrue(not plan.can_spare(hands[2]) and plan.can_spare(hands[4]))

        daughter = Town(world.district((150, 100)), people, Observer(io.StringIO(), 2))
        daughter.lineage.mother = town
        daughter.lineage.due = tick+year
        gov.towns.append(daughter)
        town.farm.planted, town.farm.ripe = 40, 160
        town.labor.annual = town.labor.balance = year*len(workers)
        town.labor.price_per_seed = 1
        town.labor.left = content.period
        stock = world.granary.bins[(101, 100)] = Stock(content)
        stock.put(content.crop.item, town.farm.bank+content.crop.seeds, tick)
        voyage = town.expedition = reinforce(town, gov.towns)
        self.assertTrue(daughter.lineage.incoming is voyage and list(voyage.party) == [hands[4]])
        self.assertTrue(voyage.units and sum(voyage.loads.values()) and not reinforce(town, gov.towns))
        gov.found(town, voyage, tick)
        self.assertTrue(len(gov.towns) == 2 and not town.expedition and not daughter.lineage.incoming)
        self.assertTrue(daughter.lineage.due == inf and not reinforce(town, gov.towns))
        self.assertTrue(hands[4] in daughter.arrivals and hands[4].slot not in town.members)
