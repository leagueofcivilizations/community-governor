"""Season and full-run counters. Never serialize server frames or credentials."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from io import StringIO
from time import perf_counter


@contextmanager
def decision_log(stream):
    """Keep one season writing and one collecting. Join and propagate failures on exit."""
    if stream.isatty():
        yield stream
        return

    def send(text):
        stream.write(text)
        stream.flush()

    class Batch(StringIO):
        pending = None

        def flush(self):
            if self.pending:
                self.pending.result()
            self.pending = writer.submit(send, self.getvalue())
            self.seek(0)
            self.truncate()

    with ThreadPoolExecutor(max_workers=1) as writer:
        log = Batch()
        try:
            yield log
        finally:
            log.flush()
            log.pending.result()


def counts(values):
    return ','.join(f'{name}:{qty}' for name, qty in sorted(values.items())) or 'none'


class Observer:
    def __init__(self, stream, number=1, *, strict=False):
        self.stream = stream
        self.number = number
        self.strict = strict
        self.totals = Counter()
        self.deaths = Counter()
        self.peak = 1
        self.worker_days = 0
        self.total_ms = self.worst = self.total_touched = 0
        self.start_tick = 0
        self.started = perf_counter()
        self.reset(0)

    def alarm(self, tick, reason):
        message = f't={tick} town={self.number} {reason}'
        print(f'ALARM {message}', flush=True)
        if self.strict:
            raise RuntimeError(message)

    def reset(self, tick):
        self.start = perf_counter()
        self.since = tick
        self.flows = Counter()
        self.losses = Counter()
        self.refusals = Counter()
        self.ms = self.slowest = self.touched = 0

    def decision(self, tick, person, job, why):
        print(f't={tick} town={self.number} id={person.ident} pos={person.pos} stamina={person.energy:.0f} '
              f'stomach={person.food:.0f} job={job} why={why}', file=self.stream)

    def refusal(self, tick, person, action, reason):
        self.refusals[reason] += 1
        print(f't={tick} town={self.number} id={person.ident} action={action} refused={reason}', file=self.stream)

    def add(self, name, amount):
        self.totals[name] += amount
        self.flows[name] += amount

    def cost(self, seconds, touched):
        elapsed = seconds * 1000
        self.ms += elapsed
        self.total_ms += elapsed
        self.slowest = max(self.slowest, elapsed)
        self.worst = max(self.worst, elapsed)
        self.touched += touched
        self.total_touched += touched

    def report(self, town, tick, final=False):
        world = town.world
        content = world.content
        store = world.granary.food(tick)
        days = store / (town.rate * content.day) if town.rate and town.members else 0
        alive = len(town.members)
        buffers = town.buffers
        convertible = town.farm.stored_food()
        clock = f't={tick} year={world.calendar_tick(tick)/content.year:.2f}'
        prefix = f'{clock} town={self.number}'
        if final:
            print(f'town_final {prefix} alive={alive} peak={self.peak} births={self.totals["births"]} '
                  f'deaths={counts(self.deaths)} store={store:.0f} days={days:.2f} convertible={convertible}')
            if self.number == 1:
                ticks = max(1, tick - self.start_tick)
                print(f'timing_final {clock} ms_avg={self.total_ms/ticks:.6f} ms_worst={self.worst:.4f} '
                      f'touched={self.total_touched/ticks:.4f} tps={(tick-self.start_tick)/(perf_counter()-self.started):.0f}')
            return
        span = tick - self.since
        plan = town.lineage
        if world.built and hasattr(plan, 'minimum'):
            print(f'coverage {prefix} hands={plan.hands} minimum={plan.minimum} required={plan.required} '
                  f'through={plan.end} due={plan.due} incoming={int(bool(plan.incoming))}')
        voyage = town.expedition
        if voyage:
            print(f'supply {prefix} site={voyage.site} order={voyage.order} opening={voyage.opening} '
                  f'pantry={world.store.count[content.staple]} incoming={voyage.incoming} '
                  f'withdrawn={voyage.withdrawals} received={voyage.receipts} meals={voyage.meals} '
                  f'expired={voyage.expired} cache={world.cache.count[content.staple]}')
        labor = town.flow.worker_days - self.worker_days
        self.worker_days = town.flow.worker_days
        print(f'food {prefix} days={days:.2f} store={store:.0f} stock={town.stock:.0f} '
              f'target={town.target:.0f} gathered={self.flows["gathered"]} fished={self.flows["fished"]} '
              f'delivered={self.flows["delivered"]} withdrawn={self.flows["withdrawn"]} '
              f'consumed={self.flows["consumed"]} pantry_meals={self.flows["pantry_meals"]} '
              f'offered={self.flows["offered"]} '
              f'hold={content.names[buffers.hold]} lead={buffers.lead} ready={buffers.ready:.0f} '
              f'convertible={convertible} crop_avg={town.flow.harvest:.0f} '
              f'checks={self.flows["pantry_checks"]} empty={self.flows["pantry_empty"]} '
              f'per_worker_day={town.flow.production:.1f} ration={town.ration} '
              f'delivery_avg={town.flow.delivered:.0f} meals_avg={town.flow.consumed:.0f} '
              f'budget={town.budget:.0f} net={town.net:.0f} need={town.need:.0f} upkeep={town.upkeep:.0f}')
        print(f'people {prefix} alive={alive} peak={self.peak} births={self.flows["births"]} deaths={counts(self.losses)} '
              f'food_crew={len(town.crew)} builders={int(town.builder is not None)} '
              f'parents={int(town.parent is not None)} idle={town.idle} refused={counts(self.refusals)} '
              f'demand={town.demand} capacity={town.capacity} stocked={town.stocked} nodes={town.nodes} '
              f'units={town.units} refill={world.refill} crew_ticks={labor * content.day:.0f} '
              f'travel_ticks={world.travel_ticks}')
        ledger = town.labor
        print(f'labor {prefix} clock={ledger.clock:.1f} lead={buffers.lead} raw={ledger.raw} '
              f'work={ledger.work:.1f} left={ledger.left} annual={ledger.annual} '
              f'balance={ledger.balance:.1f} child={ledger.child:.1f} trip={town.farm.offer_ticks:.1f} '
              f'after_birth={ledger.after_birth:.1f}')
        self.production(town.farm, prefix)
        granary = world.granary
        baked = self.flows['baked']
        stalled = bool(town.members) and convertible > town.budget and not baked
        print(f'kitchen {prefix} convertible={convertible} season={town.budget:.0f} '
              f'order={granary.limit} raw={granary.quantity(granary.item)} '
              f'incoming={sum(granary.incoming[pos] for pos in granary.kitchens)} '
              f'slots={sum(len(stock.stacks) for stock in granary.kitchens.values())} full={self.refusals["chest_full"]} '
              f'workspaces={len(granary.kitchens)} required={town.farm.workspaces} saturated={int(town.farm.saturated)} '
              f'meals={self.flows[buffers.food]} baked={baked} stalled={int(stalled)}', flush=True)
        world.travel_ticks = world.refill = 0
        if self.number == 1:
            print(f'timing {clock} ms_avg={self.ms/span:.6f} ms_worst={self.slowest:.4f} '
                  f'touched={self.touched/span:.4f} pop={len(town.people.live)} '
                  f'tps={span/(perf_counter()-self.start):.0f}', flush=True)
            self.stream.flush()
        if stalled:
            self.alarm(tick, 'over a season convertible but no meals baked')
        self.reset(tick)

    def production(self, farm, prefix):
        world, content = farm.world, farm.content
        plots = world.fields.values()
        grain = content.crop.item
        print(f'fields {prefix} annual={farm.annual} seed_need={farm.seed_need} seed_limit={farm.seed_limit} '
              f'seed_goal={farm.goal} firm={farm.firm} bridge={farm.bridge} extra_ticks={farm.expansion:.2f} bank={farm.bank} '
              f'sown={self.flows["sown"]} seeds={self.flows["seeds"]} sites={len(world.plots)} radius={world.radius} '
              f'fields={sum(bool(plot.standing) for plot in plots)} standing={sum(plot.standing for plot in plots)} '
              f'cut={self.flows["cut"]} lost={self.flows["lost"]} waiting={sum(plot.cut for plot in plots)} '
              f'hauled={self.flows["hauled"]} stored={farm.granary.quantity(grain)} target={farm.targets[grain]} '
              f'bins={len(farm.granary.bins)} extra={farm.granary.extra} moved={self.flows["moved"]} '
              f'pipeline={farm.pipeline} room={farm.room} carryover={farm.carryover} baked={self.flows["baked"]} '
              f'annex_draw={farm.town.flow.annex_draw:.0f} recovery={farm.recovery} receipts={farm.town.labor.receipts}')
        farm.carryover = 0
        for stage in farm.stages:
            inventory = ''
            if stage is farm.tend:
                inventory = f' visits={stage.produced} spare={farm.spare}'
            if stage in farm.lines:
                item, _ = farm.lines[stage]
                inventory = (f' made={self.flows[item]} stock={farm.granary.quantity(item)} target={farm.targets[item]}'
                             f' ready={stage.ready} equipped={stage.tools}')
            print(f'stage {prefix} name={stage.name} crew={stage.crew} need={stage.required} '
                  f'peak={stage.peak} worker_days={stage.assigned/content.day:.2f} '
                  f'per_worker_day={stage.rate:.2f} remaining={stage.remaining}{inventory}')
            stage.assigned = 0
            stage.peak = 0
