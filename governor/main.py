"""Translate protocol events into world changes and batch due decisions."""

import argparse
from collections import Counter
from contextlib import nullcontext
from math import inf
import sys
from time import perf_counter

from governor.content import Content
from governor.net import training
from governor.obs import Observer, counts, decision_log
from governor.people import People
from governor.town import Town, trips
from governor.world import Stock, World, distance, point


CONDITION_TICKS = 25


class Governor:
    def __init__(self, content, obs, *, start_tick=0, live=False):
        self.content = content
        self.obs = obs
        self.live = live
        self.world = World(content)
        self.people = People(content)
        self.town = self.people.origin = Town(self.world, self.people, obs)
        self.towns = [self.town]
        self.peak = 1
        self.birthplaces = {}
        self.parents = {}
        self.moving = {}
        self.started = False
        self.pace_ms = 40
        self.step = start_tick
        self.tick = start_tick
        obs.start_tick = start_tick
        obs.reset(start_tick)
        self.town.next_plan = start_tick + 1
        self.town.last_plan = start_tick + 1
        self.town.prev_plan = start_tick + 1

    def death(self, person, cause):
        person.pos = self.moving.pop(person.ident, person.pos)
        town = person.town
        town.obs.decision(self.tick, person, 'death', cause)
        town.obs.deaths[cause] += 1
        town.obs.losses[cause] += 1
        self.people.remove(person)
        if town.expedition and person in town.expedition.party:
            town.expedition.party.pop(person, None)
            town.expedition.ready.discard(person)
            town.expedition.arrived.discard(person)
            town.expedition.abandon('member died')
        town.next_plan = self.tick + 1 if town.members else inf

    def newborn(self, ident):
        """The registration and the parent's successful result can arrive in either order."""
        if ident not in self.birthplaces or ident not in self.parents:
            return
        town = self.parents.pop(ident)
        self.people.register(ident, self.birthplaces.pop(ident), self.step, town=town)
        town.obs.add('births', 1)
        self.peak = max(self.peak, len(self.people.live))
        town.next_plan = self.step + 1

    def found(self, mother, voyage, tick):
        if voyage.destination:
            town = voyage.destination
            town.lineage.incoming = None
            town.lineage.due = inf
            town.next_plan = tick
            print(f'join t={tick} town={town.obs.number} mother={mother.obs.number} '
                  f'party={len(voyage.party)} food={voyage.units} nutrition={voyage.carried:.0f} '
                  f'seeds={sum(voyage.loads.values())}', flush=True)
        else:
            town = self.settle(mother, voyage, tick)
        mother.expedition = None
        for person in voyage.party:
            self.people.join(person, town)
            town.arrivals.add(person)
            self.people.wake(person, tick)

    def settle(self, mother, voyage, tick):
        world = mother.world.district(voyage.site)
        world.built = True
        world.granary.bins[voyage.annex] = Stock(self.content)
        obs = Observer(self.obs.stream, len(self.towns) + 1, strict=self.obs.strict)
        town = Town(world, self.people, obs)
        town.lineage.mother = mother
        town.last_plan = tick
        town.farm.stations.update(project for project in voyage.party.values()
                                  if project and project is not self.content.storage)
        self.towns.append(town)
        print(f'found t={tick} year={tick/self.content.year:.4f} town={obs.number} mother={mother.obs.number} '
              f'site={world.home} distance={distance(mother.world.home, world.home)} '
              f'party={len(voyage.party)} food={voyage.units * len(voyage.party)} nutrition={voyage.carried:.0f} '
              f'seeds={sum(voyage.loads.values())} tools={len(town.farm.tools)} '
              f'store={self.content.storage.name} annex={voyage.annex} '
              f'stations={sorted(station.name for station in town.farm.stations)}',
              flush=True)
        return town

    def inventory(self, person, action, diff, data, tick):
        town = person.town
        obs = town.obs
        granary = town.world.granary
        store = granary.using.get(person.slot, town.world.store)
        if data.get('container'):
            pos = point(data['container'])
            store = (town.world.cache if pos == town.world.cache_pos else
                     granary.bins.get(pos, granary.kitchens.get(pos, store)))
        if data.get('from_store'):
            for key, amount in data['materials'].items():
                store.take(self.content.ids[key], amount, tick)
            item, qty = data['item_id'], data['qty']
            store.put(item, qty, tick, data.get('quality', ''))
            town.farm.received(item, tick)
            obs.add(item, qty)
            if item in self.content.food:
                value = self.content.food[item] * qty
                if not town.flow.baked:
                    carried = store.count[self.content.staple]
                    print(f'first_bake t={tick} year={tick/self.content.year:.4f} town={obs.number} '
                          f'output={qty} provisions_in_store={carried} '
                          f'grant_left_min={max(0, obs.totals["grant"])}', flush=True)
                town.flow.deposit(value, baked=True)
                obs.add('delivered', value)
                obs.add('baked', value)
        for change in diff.get('inv_remove', []):
            item, qty = self.content.ids[change['key']], change['qty']
            born = person.pack.take(item, qty, tick, action == 'raise')
            if action == 'store':
                store.put(item, qty, born)
                if store is town.world.cache and town.expedition:
                    town.expedition.receipts += qty
                if item == self.content.staple and person in town.arrivals:
                    obs.add('grant', qty)
                if store is town.world.cache or person in town.arrivals:
                    continue
                if store is town.world.store or item == self.content.crop.item:
                    town.farm.received(item, tick)
                if item == self.content.crop.item:
                    obs.add('hauled', qty)
                    town.flow.crop += qty * town.buffers.value[item]
                delivered = round(qty * self.content.worth(item, tick - born))
                town.flow.deposit(delivered)
                obs.add('delivered', delivered)
        for change in diff.get('inv_add', []):
            item, qty = self.content.ids[change['key']], change['qty']
            born = store.take(item, qty, tick) if action == 'retrieve' else tick
            person.pack.put(item, qty, born)
            if action == 'retrieve' and item == self.content.crop.item:
                if person.slot in granary.transfers:
                    obs.add('moved', qty)
                    obs.add('hauled', -qty)
                town.flow.crop -= qty * town.buffers.value[item]
            if action == 'retrieve' and item in self.content.food and store is not town.world.cache:
                if item == self.content.staple and not town.flow.baked:
                    obs.add('grant', -qty)
                value = round(qty * self.content.worth(item, tick - born))
                town.flow.withdrawals += value
                obs.add('withdrawn', value)
            if action in ('forage', 'fish') and item in self.content.food:
                worth = self.content.food[item] * qty
                obs.add('gathered' if action == 'forage' else 'fished', worth)
        if 'items' in data and 'container' in data and tick % CONDITION_TICKS:
            store.reconcile(data['items'], tick)

    def result(self, result):
        person = self.people.live.get(result['puppet_id'])
        if not person:
            return
        data = result.get('data', {})
        tick = data.get('clock', {}).get('tick', self.step)
        self.tick = max(self.tick, tick)
        self.people.touch(person, tick)
        action = result['action']
        diff = result.get('diff') or {}
        stats = diff.get('stats', {})
        person.energy += stats.get('stamina', 0)
        person.food += stats.get('food', 0)
        if action == 'rest':
            person.rate = self.content.rest * data.get('shelter', 1)
        elif action in ('goto', 'craft', 'build', 'fish', 'plant', 'forage', 'reap'):
            person.rate = self.content.idle
        self.inventory(person, action, diff, data, tick)
        if not result['ok']:
            person.town.obs.refusal(tick, person, action, result['reason'])
            if result['reason'] == 'no_stamina':
                person.energy = data['have']
        elif action == 'goto' and data['path_tiles']:
            if trips.confirm(person, data):
                return
        elif action == 'raise':
            person.town.obs.add('offered', data['offered'])
            self.parents[data['puppet_id']] = person.town
            self.newborn(data['puppet_id'])
        person.reply = result
        self.people.wake(person, tick + 1)

    def events(self, batch):
        tick = batch['tick']
        self.tick = max(self.tick, tick)
        for event in batch.get('seen', []):
            world = self.world
            if len(self.towns) > 1 and event['type'] == 'appeared':
                pos = point(event['data'])
                world = next((town.world for town in self.towns if pos in town.world.fields), world)
            world.observe(event, tick)
        for change in batch.get('own', []):
            self.moving[change['id']] = point(change)
        for event in batch.get('puppets', []):
            person = self.people.live.get(event['puppet_id'])
            if not person:
                continue
            self.people.touch(person, tick)
            kind = event['type']
            data = event.get('data', {})
            if kind == 'goto_done':
                self.moving.pop(person.ident, None)
                person.pos = point(data)
                self.world.survey(person.pos)
                person.energy = data['stamina']
                reason = data['reason']
                person.reply = dict(ok=reason == 'arrived', reason=reason)
                self.people.wake(person, tick + 1)
            elif kind == 'meal':
                town = person.town
                stock = person.pack if data['from'] == 'pack' else town.world.store
                if data.get('chest'):
                    pos = point(data['chest'])
                    stock = (town.world.cache if pos == town.world.cache_pos else
                             town.world.granary.kitchens.get(pos, stock))
                item = self.content.ids[data['item']]
                stock.take(item, data['qty'], tick, meal=True)
                if stock is town.world.cache and town.expedition:
                    town.expedition.meals += data['qty']
                person.food = min(self.content.full, person.food + data['food'])
                town.flow.meals += data['food']
                town.obs.add('consumed', data['food'])
                if stock is not person.pack and stock is not town.world.cache:
                    town.obs.add('pantry_meals', data['food'])
                    if stock is not town.world.store:
                        town.flow.annex_meals += data['food']
                    if item == self.content.staple and not town.flow.baked:
                        town.obs.add('grant', -data['qty'])
            elif kind == 'died':
                self.death(person, data['cause'])

    def frame(self, frame):
        kind = frame['type']
        data = frame.get('data', {})
        if kind == 'auth_ok':
            clock = data.get('clock') or {}
            if clock.get('pace_ms'):
                self.pace_ms = clock['pace_ms']
            puppets = [body for body in data['puppets'] if not body.get('dead')]
            if not self.started:
                for body in puppets:
                    self.people.register(body['puppet_id'], point(body), self.tick, founder=True)
                    self.world.survey(point(body))
                self.started = True
            else:
                present = {body['puppet_id']: body for body in puppets}
                for ident in list(self.people.live):
                    if ident not in present:
                        self.death(self.people.live[ident], 'unknown')
                for ident, body in present.items():
                    pos = point(body)
                    if ident in self.people.live:
                        person = self.people.live[ident]
                        person.pos = pos
                        self.world.survey(pos)
                        if person.job:
                            person.job.close()
                            person.job = None
                        person.destination = person.trip = person.reply = None
                        self.people.touch(person, self.tick)
                        self.people.wake(person, self.tick + 1)
                    else:
                        self.people.register(ident, pos, self.tick, founder=body.get('name') == 'founder')
                        self.world.survey(pos)
                self.moving.clear()
                for town in self.towns:
                    if town.members:
                        town.next_plan = self.tick + 1
        elif kind == 'terrain':
            self.world.terrain(data)
            for town in self.towns[1:]:
                town.world.plots.clear()
                town.world.plots_ready = False
        elif kind == 'puppet_registered':
            self.birthplaces[frame['puppet_id']] = point(data)
            self.newborn(frame['puppet_id'])
        elif kind == 'puppet_removed' and frame['puppet_id'] in self.people.live:
            self.death(self.people.live[frame['puppet_id']], 'unknown')
        elif kind == 'tick':
            self.tick = max(self.tick, data.get('sim_tick', 0))
        elif kind == 'clock_changed' and '(founder)' in data.get('waiting_for', []):
            if not self.live and self.started and self.step > 0 and len(self.people.live) == 1:
                self.death(next(iter(self.people.live.values())), 'unknown')
        elif kind == 'faction_events':
            self.events(data)
        elif kind == 'action_results':
            for result in frame['results']:
                self.result(result)
        elif kind == 'action_result':
            self.result(frame)
        elif kind in ('error', 'auth_fail'):
            raise RuntimeError(f'protocol {kind}: {frame.get("error", "")}'.strip())

    def report(self, tick, final=False):
        deaths = Counter()
        for town in self.towns:
            deaths.update(town.obs.deaths)
            town.obs.report(town, tick, final)
        births = sum(town.obs.totals['births'] for town in self.towns)
        print(f'{"final" if final else "population"} t={tick} year={tick/self.content.year:.2f} '
              f'alive={len(self.people.live)} peak={self.peak} births={births} deaths={counts(deaths)} '
              f'towns={len(self.towns)}', flush=True)

    def play(self, client, years):
        last = self.content.year * years
        elapsed = 0
        while True:
            frame = client.receive()
            start = perf_counter()
            elapsed += client.decode_seconds
            if frame['type'] != 'step':
                self.frame(frame)
                elapsed += perf_counter() - start
                if self.started and not self.people.live:
                    break
                continue
            self.step = tick = frame['data']['tick']
            self.tick = tick - 1
            deadline = last + 1
            for town in self.towns:
                town.world.tick = tick
                if self.started and tick >= town.next_plan:
                    for ident, pos in self.moving.items():
                        if person := self.people.live.get(ident):
                            self.people.touch(person, tick)
                            person.pos = pos
                    self.moving.clear()
                    voyage = town.expedition
                    if voyage and len(voyage.arrived) == len(voyage.party):
                        self.found(town, voyage, tick)
                    town.plan(tick, self.towns)
                deadline = min(deadline, town.next_plan)
            if tick > 1 and (tick - 1) % self.content.season == 0:
                self.report(tick - 1)
            if tick > last:
                break
            actions = self.people.decisions(tick)
            if actions:
                client.send(dict(type='actions', actions=actions))
            done = dict(type='done', tick=tick)
            until = min(self.people.next_due(), deadline)
            if not actions and until > tick + 1:
                done.update(until=until, wake='news')
            client.send(done)
            self.obs.cost(elapsed + perf_counter() - start, len(self.people.touched))
            self.people.touched.clear()
            elapsed = 0
        self.report(self.tick, final=True)

    def play_live(self, client):
        """Drive decisions against a live-clock world (no step or done frames)."""
        self.live = True
        anchor_tick, anchor_at = self.tick, perf_counter()
        last_tick = self.tick
        last_season = self.tick // self.content.season
        last_rx = anchor_at
        burst_end = anchor_at + 2.0
        while perf_counter() < burst_end:
            frame = client.receive(timeout=0.15)
            if frame is None:
                if self.started and self.world.tiles:
                    break
                continue
            last_rx = perf_counter()
            self.frame(frame)
            if self.tick > anchor_tick:
                anchor_tick, anchor_at = self.tick, last_rx
                last_tick = max(last_tick, self.tick)
        if self.started and not self.people.live:
            self.report(self.tick, final=True)
            return
        while True:
            tps = 1000 / max(1, self.pace_ms)
            now_at = perf_counter()
            est = max(last_tick, self.tick, anchor_tick + min(200, int((now_at - anchor_at) * tps)))
            next_plan = min(town.next_plan for town in self.towns)
            next_wake = min(self.people.next_due(), next_plan)
            if client.has_buffered():
                wait = 0.0
            elif next_wake <= est:
                wait = 0.005
            else:
                wait = min(0.04, max(0.005, (next_wake - est) / tps))
            frame = client.receive(timeout=wait)
            start = perf_counter()
            elapsed = 0
            while frame is not None:
                last_rx = perf_counter()
                elapsed += client.decode_seconds
                self.frame(frame)
                if self.tick > anchor_tick:
                    anchor_tick, anchor_at = self.tick, last_rx
                if self.started and not self.people.live:
                    self.report(self.tick, final=True)
                    return
                if not client.has_buffered():
                    break
                frame = client.receive(timeout=0.0)
            now_at = perf_counter()
            if now_at - last_rx >= 15.0:
                client.send({'type': 'ping'})
                last_rx = now_at
            tick = max(last_tick, self.tick + 1, anchor_tick + min(200, int((now_at - anchor_at) * tps)))
            last_tick = self.step = tick
            if not self.started:
                continue
            ran = False
            for town in self.towns:
                town.world.tick = tick
                if tick >= town.next_plan:
                    ran = True
                    for ident, pos in self.moving.items():
                        if person := self.people.live.get(ident):
                            self.people.touch(person, tick)
                            person.pos = pos
                    self.moving.clear()
                    voyage = town.expedition
                    if voyage and len(voyage.arrived) == len(voyage.party):
                        self.found(town, voyage, tick)
                    town.plan(tick, self.towns)
            season = (tick - 1) // self.content.season
            if season > last_season:
                last_season = season
                self.report(season * self.content.season)
            actions = self.people.decisions(tick)
            if actions:
                ran = True
                client.send(dict(type='actions', actions=actions))
            if ran or elapsed:
                self.obs.cost(elapsed + perf_counter() - start, len(self.people.touched))
                self.people.touched.clear()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--train', required=True, action='store_true')
    parser.add_argument('--strict', action='store_true', help='stop on a health or founding alarm')
    parser.add_argument('--seed', type=int, default=42)
    parser.add_argument('--years', type=int, default=30)
    parser.add_argument('--port', type=int, default=19560)
    parser.add_argument('--decisions', help='write decisions here instead of stderr')
    args = parser.parse_args()
    if args.years < 1:
        parser.error('--years must be positive')
    with training(args.seed, args.port) as (client, data):
        with open(args.decisions, 'w') if args.decisions else nullcontext(sys.stderr) as stream:
            print(f'seed={args.seed} years={args.years}', flush=True)
            with decision_log(stream) as log:
                Governor(Content(data), Observer(log, strict=args.strict)).play(client, args.years)
