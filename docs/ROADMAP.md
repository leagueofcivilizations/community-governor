# What can still go wrong

The alpha plays through a health alarm. That changes what happens after
a missed batch. It doesn't make a pantry with no cooks safe.

## Known issues

- **Measured** · `6c45d6f`, seeds 1–3, 200-year attempts, [command and
  results](../README.md#how-far-does-it-get). Seed 1 grew but lost five to
  starvation. Seed 2 shrank from 685 at 160 to 582 at 200 with only old-age
  deaths. Seed 3 lost 300 to old age in years 140–160 alone. At 172.75
  its first town had three workspaces, 22,339,200 convertible nutrition
  and no hands. There is no 200-year score for that seed on this commit.
- **Observed** · On `64f1e0f`, [seed 3 continued](FINDINGS.md#playing-past-the-alarm)
  but town 1 was empty by year 173.25. Its unprocessed stores kept
  triggering alarms through year 200. Empty towns no longer emit stalled
  alarms.
- **Observed** · Slow decisions are still untraced. On `6c45d6f`, seed 3,
  the season ending at 135.25 had 657 people and an 88.65 ms interval.
  Seed 2 at 170.50 had 670 people and a 104.93 ms interval. Seed 3 also
  hit 119.20 ms at only 342 people (168.25). The logs time the controller,
  not the individual call. Profile these windows before blaming town size.
- **Measured** · Seed 4 previously ended at year 5.62 on `115f02c`: the lone
  founder accepted a 175-tile barrier detour while hungry away from home
  (`trips.confirm` only checked material trips from home), and a failed return
  walk could blacklist `world.home` in `jobs.travel`. Recalling lethal
  outbound detours, protecting `world.home` from blacklisting, and clearing
  stale replies on new jobs fixed it: Seed 4 now reaches **116 alive at year
  60** (116 births, `old_age:1`, 0 alarms). The reported 1024 × 1024
  procedural setup still needs a direct test.

## Three rules to retire

These are exceptions to the normal crew bids, not three general solutions.
Remove them one at a time. Repeat from founding as well as near the failure.

1. **Reaper handoff** (`Farm.processors`). At the last dispatch, take a
   qualified local reaper back for a batch if no ready processor is home.
   **Observed** · In a removal trial based on `6de1651`, seed 1, all three
   hands in town 4 went reaping. At 139.50 there was no bake despite
   166,400 convertible. **Hypothesis** · Reserve a named person for the
   first batch before matching reapers, with a return time for any trip.
2. **Sole processor at harvest** (`Farm.plan`). Keep the last equipped
   hand in a remote town off wild trips before the first bake of the season.
   **Observed** · A separate removal trial based on `6de1651`, seed 1,
   left a substitute with two stamina at the bake assignment in town 3.
   It missed year 117.50. **Hypothesis** · Check the substitute's tool,
   return and recharge through the final craft, not just the milling step.
3. **Startup gathering radius** (`Town.provision`). Before any baking,
   limit the sole essential hand's wild launches to the field district.
   **Observed** · In a seed 3 diagnostic starting on `65e897e`, a 43-tile
   launch at tick 1176001 missed the close. With `261f866` enabled after
   year 190 the batch landed, but later trips still cost two lives.
   **Hypothesis** · Use the same food and return budget for gathering,
   scouting and processing, even before the first finished meal.

## Next design: one plan per town

**Hypothesis** · Plan for steady working crews over a lifetime. Another
town is a way to reach land, not a score in itself. None of the following
changes is part of the alpha.

### Plan births, not just permission to raise

Keep the age distribution from births, arrivals, departures and deaths.
Project working age, retirements and likely deaths over a lifetime. Use
the game's age distribution, not an invented death date for each person.
Spread replacement births over the time it takes a child to grow up.
Add growth only where land and net food allow it. Today's reserve, flow
and labor checks remain limits. Passing them need not trigger a birth.

### Give each shift to a person

Schedule kitchen batches, cuts, hauls and care with actual tools, expected
return times and stamina. Derive hours from those assignments instead of
running a second, independent labor plan. Give each station apprentices
from different age groups before the last experienced crew retires.

### Share one departure schedule

Keep founding bids and requests for settlers in one queue. Compare the
first expected staffing gap with the cost of waiting for new land. Include
time to fill the cache and travel. Let one order wait without losing its
place. The donor must still cover its own shifts. Log whether soil, reach,
pack room or a missing qualification ruled out a departure.

### Let kitchens follow qualified people

Size space from expected meals. Open a workspace only when a qualified
person can cover it. Close a spare one when demand or staff falls. If no
one can cover the next batch, show that gap early enough to train or send
someone. Closing a chest cannot solve a shortage of people by itself.

## How to test it

- First replay seed 3's age counts offline. Compare planned births with
  the burst in years 80–100. Record forecast versus actual hands by year.
- Run seed 3 from founding to 200. Check each decade's old-age deaths
  against births and arrivals. Look for zero starvation and no kitchen alarms.
- Run seed 1 to 200. Check every town for missing hands and starvation.
- Run all three seeds. Report the [standard table](../CONTRIBUTING.md#check-and-compare)
  and counts at 120, 160 and 200 against `6c45d6f` and `65e897e`. Include
  slow intervals and people touched per tick. Don't drop a stopped seed.
