from contextlib import redirect_stdout
from io import BytesIO, StringIO
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from governor import jobs
from governor.main import Governor, Observer, Town
from governor.net import WebSocket
from governor.town.founding import Expedition
from governor.town.trips import Trip
from tests.test_town import catalog
from tools.bench import summarize


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.content = catalog()
        self.gov = Governor(self.content, Observer(StringIO()))
        self.town = self.gov.town
        self.world = self.gov.world
        self.world.built = True
        self.world.home = (10, 10)
        self.world.tick = 1
        self.person = self.gov.people.register(1, self.world.home, 1, founder=True)
        self.output = self.enterContext(redirect_stdout(StringIO()))

    def test_return_includes_processing_energy(self):
        content = self.content
        farm = self.town.farm
        for tool in farm.tools:
            self.person.pack.put(tool, 1, 0)
        self.town.plan(1)
        cost = self.town.buffers.batch_energy
        self.assertEqual(cost, 2 * content.chain[0][1].cost + content.chain[1][1].cost)
        farm.stage_shift(self.town.roster.offers, content.period, cost, cost)
        shift = farm.shifts[self.person.slot]
        self.world.observe(dict(id=2, type='appeared', entity='resource', name=content.names[content.staple],
                                data=dict(x=11, y=10, stock=5)), 1)
        trip = Trip(self.world.home, 0, None, content.season - 1, cost, 0, content.full, 1)
        with patch('governor.town.trips.forage', return_value=trip):
            self.assertIsNone(self.town.source(self.person, {content.staple}, shift=shift))
            trip.energy += cost
            self.assertIsNotNone(self.town.source(self.person, {content.staple}, shift=shift))

    def expedition(self, project=None, destination=None):
        site = (11, 10)
        self.world.cache_pos = self.world.home
        self.world.centers.add(site)
        voyage = Expedition(self.town, site, {self.person: project}, {self.person: 0}, 0, 1, destination)
        self.town.expedition = voyage
        return voyage

    def test_unreachable_reinforcement_releases_both_towns(self):
        daughter = Town(self.world.district((11, 10)), self.gov.people, Observer(StringIO(), 2))
        voyage = daughter.lineage.incoming = self.expedition(destination=daughter)
        self.world.blocked.add(voyage.site)
        self.assertEqual(list(voyage.travel(self.person, None)), [])
        self.assertIsNone(self.town.expedition)
        self.assertIsNone(daughter.lineage.incoming)
        self.assertEqual(self.town.next_plan, 2)
        self.assertIn('unreachable settlement', self.output.getvalue())

    def test_failed_build_cancels_travel_after_reply(self):
        project = self.content.storage
        voyage = self.expedition(project)
        other = self.gov.people.register(2, self.world.home, 1, founder=True)
        voyage.party[other] = project
        voyage.loads[other] = 0
        pending = voyage.travel(other, project)
        self.assertEqual(next(pending)[0], 'goto')
        build = voyage.travel(self.person, project)
        self.assertEqual(next(build)[0], 'goto')
        self.person.pos = voyage.site
        self.assertEqual(build.send({'ok': True})[0], 'build')
        with self.assertRaises(StopIteration):
            build.send({'ok': False})
        other.pos = voyage.site
        with self.assertRaises(StopIteration):
            pending.send({'ok': True})
        self.assertIsNone(other.destination)
        self.assertIsNone(self.town.expedition)
        self.assertNotIn(voyage.site, self.world.centers)
        self.assertEqual(self.output.getvalue().count('ALARM '), 1)

    def test_strict_annex_failure(self):
        self.town.obs.strict = True
        project = self.content.storage
        voyage = self.expedition(project)
        build = voyage.travel(self.person, project)
        next(build)
        self.person.pos = voyage.site
        build.send({'ok': True})
        with self.assertRaisesRegex(RuntimeError, 'annex'):
            build.send({'ok': True})
        self.assertIsNone(self.town.expedition)

    def test_bench_distinguishes_extinction_from_incomplete_output(self):
        lines = ['population year=20.00 alive=4', 'ALARM t=123',
                 'timing_final ms_avg=0.1 ms_worst=1 touched=2',
                 'final year=27.00 alive=0 peak=5 births=4 deaths=unknown:5 towns=1']
        self.assertEqual(summarize(lines, [20, 40, 45]),
                         ['4', '0', '0', '5', '4', 'unknown:5', '1', '0.1', '1', '2', '1'])
        with self.assertRaises(ValueError):
            summarize(lines[:-1], [20, 40])

    def test_websocket_upgrade_preserves_query_string(self):
        sent = bytearray()

        class FakeSocket:
            def sendall(self, data):
                sent.extend(data)

        ws = WebSocket(FakeSocket(), BytesIO(b'HTTP/1.1 400 Bad Request\r\n\r\n'))
        with self.assertRaises(ConnectionError):
            ws.upgrade(urlsplit('ws://127.0.0.1:18080/ws?player_key=demo'))
        self.assertTrue(sent.startswith(b'GET /ws?player_key=demo HTTP/1.1\r\n'))

    def test_tick_zero_clock_changed_keeps_founder_and_final_report_handles_zero(self):
        self.gov.started = True
        self.gov.step = 0
        self.gov.frame({'type': 'clock_changed', 'data': {'waiting_for': ['(founder)']}})
        self.assertEqual(len(self.gov.people.live), 1)
        self.town.obs.report(self.town, 0, final=True)
        self.assertIn('timing_final t=0 ', self.output.getvalue())

    def test_settle_too_close_rejects_stone_and_moves_away(self):
        land = next(iter(self.content.crop.terrain))
        for x in range(40):
            for y in range(40):
                self.world.tiles[x, y] = land
        self.world.home = (10, 10)
        stone = (11, 10)
        self.person.pos = stone
        self.world.survey(stone)
        job = jobs.settle(self.world, self.person, stone, 'full')
        self.assertEqual(next(job)[0], 'plant')
        next_step = job.send({'ok': False, 'reason': 'too_close'})
        self.assertIsNone(self.world.home)
        self.assertIn(stone, self.world.rejected_stones)
        self.assertEqual(next_step[0], 'goto')

    def test_expedition_abandons_on_member_death_and_cache_shortfall(self):
        other = self.gov.people.register(2, self.world.home, 1, founder=True)
        voyage = self.expedition()
        voyage.party[other] = None
        voyage.loads[other] = 0
        self.gov.death(other, 'starvation')
        self.assertIsNone(self.town.expedition)
        self.assertNotIn(voyage.site, self.world.centers)

        voyage2 = self.expedition()
        voyage2.units = 5
        voyage2.departing = True
        job = voyage2.travel(self.person, None)
        self.assertEqual(next(job)[0], 'retrieve')
        with self.assertRaises(StopIteration):
            job.send({'ok': False, 'reason': 'no_item'})
        self.assertIsNone(self.town.expedition)

    def test_empty_town_does_not_emit_stalled_alarm(self):
        self.town.plan(1)
        crop = self.content.crop.item
        self.world.store.put(crop, 200, 1)
        self.town.budget = 100
        self.gov.people.remove(self.person)
        self.town.obs.report(self.town, self.content.season)
        self.assertNotIn('ALARM ', self.output.getvalue())

    def test_empty_farmland_is_cached_until_new_terrain(self):
        calls = 0
        real = self.world.field_sites

        def counted():
            nonlocal calls
            calls += 1
            return real()

        with patch.object(self.world, 'field_sites', side_effect=counted):
            self.assertIsNone(self.world.farmland())
            self.assertIsNone(self.world.farmland())
            self.assertEqual(calls, 1)
            self.world.terrain({'x': 0, 'y': 0, 'tiles': [[next(iter(self.content.crop.terrain))]]})
            self.world.farmland()
            self.assertEqual(calls, 2)

    def test_hungry_away_gatherer_returns_home_instead_of_chaining_wild_trip(self):
        self.world.store.put(self.content.staple, 50, 1)
        self.town.plan(1)
        self.person.pos = (34, 27)
        self.person.food = 230
        self.world.observe(dict(id=99, type='appeared', entity='resource',
                                name=self.content.names[self.content.staple],
                                data=dict(x=40, y=30, stock=5)), 1)
        job = self.town.provision(self.person, 0, True)
        self.assertEqual(next(job), ('goto', '10,10'))

    def test_multi_kitchen_orders_do_not_claim_raw_from_other_kitchen(self):
        grain = self.content.crop.item
        granary = self.world.granary
        other = (11, 10)
        granary.kitchens[other] = type(self.world.store)(self.content)
        granary.kitchens[other].put(grain, 100, 1)
        self.town.plan(1)
        mill = next(iter(self.town.farm.lines))
        list(self.town.buffers.orders(self.town.farm.lines, granary, 0, 50_000))
        self.assertEqual(granary.limits[None], 0)
        self.assertGreater(granary.limits[other], 0)
        self.assertNotIn(None, mill.orders)
        self.assertIn(other, mill.orders)

    def test_websocket_permessage_deflate_decompresses_server_frame(self):
        import zlib
        payload = b'{"type":"tick","data":{"sim_tick":42}}'
        comp = zlib.compressobj(6, zlib.DEFLATED, -zlib.MAX_WBITS)
        raw = comp.compress(payload) + comp.flush(zlib.Z_SYNC_FLUSH)
        raw = raw[:-4]
        frame = bytes([0x80 | 0x40 | 0x01, len(raw)]) + raw
        ws = WebSocket(None, BytesIO(frame))
        ws.deflate = True
        ws.inflater = zlib.decompressobj(-zlib.MAX_WBITS)
        self.assertEqual(ws.receive(), {'type': 'tick', 'data': {'sim_tick': 42}})

    def test_live_start_tick_ages_founder_and_reconnect_keeps_state(self):
        start_tick = 1_300_000
        gov = Governor(self.content, Observer(StringIO()), start_tick=start_tick, live=True)
        gov.frame({'type': 'auth_ok', 'data': {
            'clock': {'budget_ms': 0, 'pace_ms': 40},
            'puppets': [{'puppet_id': 7, 'name': 'founder', 'dead': False, 'x': 100, 'y': 200}],
        }})
        founder = gov.people.live[7]
        self.assertAlmostEqual(founder.age(start_tick), 18.0)
        self.assertEqual(founder.food, self.content.full)
        self.assertTrue(founder.worker(start_tick))
        gov.tick = start_tick + 50
        gov.frame({'type': 'auth_ok', 'data': {
            'clock': {'budget_ms': 0, 'pace_ms': 40},
            'puppets': [{'puppet_id': 7, 'name': 'founder', 'dead': False, 'x': 102, 'y': 201}],
        }})
        self.assertIs(gov.people.live[7], founder)
        self.assertEqual(founder.pos, (102, 201))
        self.assertAlmostEqual(founder.age(start_tick + 50), 18.0 + 50 / self.content.year)

    def test_travel_never_blacklists_home_and_fresh_job_clears_stale_reply(self):
        self.person.pos = (20, 20)
        walk = jobs.travel(self.world, self.person, self.world.home)
        self.assertEqual(next(walk), ('goto', '10,10'))
        with self.assertRaises(StopIteration):
            walk.send({'ok': False, 'reason': 'too_far'})
        self.assertNotIn(self.world.home, self.world.blocked)

        self.person.job = None
        self.person.reply = {'ok': False, 'reason': 'interrupted'}
        self.town.plan(1)
        self.person.execute(self.town)
        self.assertIsNone(self.person.reply)

    def test_confirm_recalls_lethal_outbound_food_detour_but_never_walk_home(self):
        from governor.town import trips
        self.world.store.put(self.content.staple, 50, 1)
        self.person.pos = (30, 30)
        self.person.food = 300
        self.person.energy = 100
        target = (40, 30)
        self.person.destination = target
        self.person.trip = trips.Trip(target, 5, None, 100, 50, 100, 100, 50)
        self.assertFalse(trips.confirm(self.person, {'path_tiles': 175, 'eta_ticks': 450}))
        self.assertIn(((30, 30), target), self.world.crossings)

        self.person.destination = self.world.home
        self.person.trip = trips.Trip(self.world.home, 0, None, 100, 50, 100, 100, 50)
        self.assertTrue(trips.confirm(self.person, {'path_tiles': 175, 'eta_ticks': 450}))

    def test_calendar_offset_syncs_restored_world_seasons(self):
        from governor.main import Governor
        from governor.obs import Observer
        gov = Governor(self.content, Observer(StringIO()), start_tick=1380250, live=True)
        # Restored world: sim_tick=1380250 (sim phase 250 = fake spring),
        # but world year=2715.5417 -> world phase 3250 (real autumn).
        gov.frame({'type': 'tick', 'data': {'sim_tick': 1380250, 'year': (2715 * 6000 + 3250) / 6000.0}})
        self.assertEqual(gov.world.phase(1380250), 3250)
        self.assertEqual(gov.world.phase(1380250 + 2750), 0)
        # Coarse 2-decimal action_result game_time must not wobble exact offset.
        exact_off = gov.world.calendar_offset
        gov.sync_calendar(1380260, 2715.55, exact=False)
        self.assertEqual(gov.world.calendar_offset, exact_off)
        # Fresh world stays at offset 0 even with 4-decimal game_time rounding.
        fresh = Governor(self.content, Observer(StringIO()), start_tick=0, live=False)
        fresh.sync_calendar(49, 0.0082)
        self.assertEqual(fresh.world.calendar_offset, 0)

    def test_stock_load_rows_preserves_freshness(self):
        from governor.world import Stock
        stock = Stock(self.content)
        staple_name = self.content.names[self.content.staple]
        stock.load_rows([{'key': staple_name, 'qty': 10, 'freshness': 0.5}], now=50000)
        expected = 10 * self.content.food[self.content.staple] * 0.5
        self.assertAlmostEqual(stock.food(50000), expected, delta=1.0)

    def test_sync_live_recovers_settled_camp_and_puppets(self):
        from governor.main import Governor
        from governor.obs import Observer
        staple = self.content.names[self.content.staple]
        crop = self.content.names[self.content.crop.item]
        storage = self.content.storage.name
        stone = self.content.names[self.content.stone]
        station_name = next(s.name for _, r in self.content.chain for s in r.stations)
        tool_name = self.content.names[next(t for _, r in self.content.chain for t in r.tools)]

        class FakeClient:
            def __init__(self):
                self.replies = []

            def send(self, frame):
                out = []
                for act in frame.get('actions', []):
                    pid, verb, arg = act['puppet_id'], act['action'], act.get('arg', '')
                    clock = {'tick': 1400000, 'game_time': (2715 * 6000 + 3000) / 6000.0}
                    if verb == 'status':
                        age = 29.5 if pid == 10 else 0.2
                        out.append({'puppet_id': pid, 'action': 'status', 'ok': True,
                                    'data': {'clock': clock, 'age_years': age,
                                             'stats': {'stamina': 800, 'food': 9100},
                                             'faction': {'state': 'settled'}}})
                    elif verb == 'inventory':
                        items = [{'name': tool_name, 'qty': 1}] if pid == 10 else []
                        out.append({'puppet_id': pid, 'action': 'inventory', 'ok': True,
                                    'data': {'clock': clock, 'items': items}})
                    elif verb == 'look':
                        out.append({'puppet_id': pid, 'action': 'look', 'ok': True,
                                    'data': {'clock': clock, 'buildings': [
                                        {'name': stone, 'x': 50, 'y': 50, 'passable': False, 'complete': True},
                                        {'name': storage, 'x': 51, 'y': 50, 'passable': True, 'complete': True},
                                        {'name': storage, 'x': 52, 'y': 50, 'passable': True, 'complete': True},
                                        {'name': station_name, 'x': 51, 'y': 51, 'passable': True, 'complete': True},
                                    ], 'resources': [], 'fires': []}})
                    elif verb == 'examine':
                        rows = ([{'key': staple, 'qty': 40, 'freshness': 0.9}] if '@51,50' in arg
                                else [{'key': crop, 'qty': 6, 'freshness': 1.0}])
                        out.append({'puppet_id': pid, 'action': 'examine', 'ok': True,
                                    'data': {'clock': clock, 'items': rows}})
                self.replies.append({'type': 'action_results', 'results': out})

            def receive(self, timeout=0.0):
                return self.replies.pop(0) if self.replies else None

        gov = Governor(self.content, Observer(StringIO()), start_tick=1400000, live=True)
        gov.frame({'type': 'auth_ok', 'data': {'clock': {'pace_ms': 40}, 'puppets': [
            {'puppet_id': 10, 'name': 'founder', 'dead': False, 'x': 51, 'y': 50},
            {'puppet_id': 11, 'name': 'child1', 'dead': False, 'x': 51, 'y': 50},
        ]}})
        gov.sync_live(FakeClient())
        self.assertTrue(gov.world.built)
        self.assertEqual(gov.world.home, (51, 50))
        self.assertEqual(gov.world.stone, (50, 50))
        self.assertEqual(gov.world.phase(1400000), 3000)
        self.assertIn((52, 50), gov.world.granary.bins)
        self.assertEqual(gov.world.granary.total, 6)
        self.assertGreater(gov.world.granary.food(1400000), 1000)
        self.assertTrue(any(s.name == station_name for s in gov.town.farm.stations))
        self.assertAlmostEqual(gov.people.live[10].age(1400000), 29.5, delta=0.05)
        self.assertAlmostEqual(gov.people.live[11].age(1400000), 0.2, delta=0.05)
        self.assertEqual(gov.people.live[10].pack.count[self.content.stone], 0)
        self.assertEqual(gov.people.live[10].pack.count[self.content.ids[tool_name]], 1)
