"""One childhood of working hands against the current crop and kitchen orders."""

from bisect import bisect_right
from math import inf

from governor.content import ADULT, RETIRE


class Lineage:
    def __init__(self, town):
        self.town = town
        self.mother = None
        self.incoming = None
        self.due = inf
        self.tools = ()

    def plan(self, tick, workers):
        """Only retirements can lower coverage; count same-day graduates first."""
        town = self.town
        roster, year = town.roster, town.content.year
        self.end = tick + ADULT * year
        self.hands = self.minimum = len(workers)
        self.required = town.labor.required
        due = tick if self.minimum < self.required else inf
        graduates = bisect_right(roster.births, (tick - ADULT * year, inf))
        remaining = self.minimum
        retiring = sorted(roster.offers[slot].retire for slot in workers if roster.offers[slot].retire <= self.end)
        for date in retiring:
            remaining -= 1
            adults = bisect_right(roster.births, (date - ADULT * year, inf))
            hands = remaining + adults - graduates
            self.minimum = min(self.minimum, hands)
            if hands < self.required:
                due = min(due, date)

        tools = ()
        if any(call.capacity < call.batches for call in roster.windows):
            due = tick
        self.holders = {}
        for stage, call in roster.calls.items():
            if not call.recipe.tools:
                continue
            qualified = [roster.offers[slot].retire for slot in workers
                         if roster.offers[slot].tools.issuperset(call.recipe.tools)]
            self.holders[stage] = sum(date > self.end for date in qualified)
            last = max(qualified, default=tick)
            if any(window.recipe == call.recipe and window.capacity < window.batches for window in roster.windows):
                last = tick
            if last <= self.end and (not tools or last < due):
                tools = call.recipe.tools
                due = min(due, last)
        if self.mother and not self.incoming and (due < inf) != (self.due < inf):
            print(f'lineage t={tick} town={town.obs.number} mother={self.mother.obs.number} '
                  f'hands={len(workers)} minimum={self.minimum} required={self.required} '
                  f'through={self.end} due={due} tools={tools}', flush=True)
        self.due, self.tools = due, tools

    def can_spare(self, person):
        """The candidate works throughout the horizon. Remove their shifts, not just a head."""
        roster = self.town.roster
        if self.minimum <= self.required or self.due < inf:
            return False
        offer = roster.offers[person.slot]
        for stage, count in self.holders.items():
            if count <= 1 and offer.tools.issuperset(roster.calls[stage].recipe.tools):
                return False
        return all(call.capacity - call.hands.get(person.slot, 0) >= call.batches for call in roster.windows)
