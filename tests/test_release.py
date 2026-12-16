from contextlib import redirect_stdout
from io import StringIO
import unittest
from unittest.mock import patch

from governor.main import Governor, Observer, Town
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
