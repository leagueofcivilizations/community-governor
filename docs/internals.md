# Inside the planner

Start with one question: **can the town serve its next meal?** Trace it
from `Town.plan` to `Farm.plan`, `Labor.pull` and `Farm.processors`.
Then follow one order through `Town.assign` to `jobs/fields.py` and back
through `Governor.inventory`. Paths here are relative to `governor/`.

## What changes on a tick?

`net` starts `lociv train --json`. It fetches `/api/content` once and opens
a local WebSocket. `main.py` applies results and events before dispatch.
The next step's plan uses stock through the previous tick. An accepted
walk isn't a completed walk: wait for `goto_done`.

`people` stores a slot per person. The heap holds `(due tick, slot)` pairs.
A new wake time supersedes old entries. A job generator yields an action,
a tick to wake on, or `None` to park until recalled. Results go back to the
same generator. Use `finally` to release a claim when a job closes early.
The town wakes parked people when it assigns a crew or needs substitutes.

Positions in transit can wait until arrival or the next plan. `world`
remembers resources outside current sight and indexes them by item and map
cell. There is no `look`, `status` or inventory polling loop. A `step`
ends with at most one batch of actions and a `done`. Use `until` and
`wake: news` when the next decision can wait.

`Town.plan` runs each calendar meal, after a membership change and on
selected kitchen receipts. `town/roster.py` cuts a sorted list of birth
dates into age bands. It refreshes bids on changes, meals and birthdays.
The full membership and pack audit runs once a season, not every tick.

## What counts as food?

`content` maps keys to integer IDs. It resolves material tags, build
requirements and tools, then walks single-input recipes backwards from
food to an annual crop. Among eligible starter chains it chooses the most
nutrition per raw unit after a year's storage. This isn't a general planner
for mixed ingredients or recipes with skill requirements.

`world/stock.py` tracks stack age and quantity in packs and stores.
Meals can arrive before an action result. In-store crafts have separate
material and output counts. A container snapshot corrects quantities, not
ages. Skip this correction on condition ticks (`CONDITION_TICKS` in
`main.py`, game rules §6) when same-tick meals may still be in flight.

Keep three quantities separate:

| Question | Log field | What counts |
| --- | --- | --- |
| Can someone eat now? | `food store` | Estimated edible nutrition in the town's pantries. |
| Can we make more? | `kitchen convertible` | Whole batches in stores above the planting bank, even without a cook. |
| Can we pay for growth? | `food net` | Net deliveries per season minus meals, not a count of stacks. |

`food stock` also includes packs at the seasonal audit. A birth cannot
spend a pack, an uncut field or a promised delivery. For a birth, even
stored batches need the stations and timely hands to process them.

Credit the crop on receipt. Subtract seed withdrawals. A transfer between
stores isn't new income. Baking changes the form of food; it doesn't pay
for the harvest twice. `food delivered` includes fresh bakes, while
`delivery_avg` uses net crop and edible transfers. `consumed` counts meal
value before the stomach clips it. `offered` is what births actually cost.

## From a meal to a shift

1. `Town.forecast` prices today's mouths at the observed meal cost, never
   below basal drain. Use the larger of that estimate and recent meals as
   the seasonal budget. An empty store shouldn't teach the town to eat less.
2. `town/buffers.py` selects the longest-keeping stage of the chain for
   the reserve. `lead` is the time to replace a finished batch, including
   recharge and dispatch between stages. `ready` is demand over that lead.
3. `town/labor.py` divides edible stock by demand per tick to get `clock`.
   Work backwards from missing meals in whole batches. Subtract inputs on
   hand and work in progress. A missing input calls for a haul or a cut,
   not a cook with nothing to cook. One shift costs one meal interval.
4. `town/farm.py` matches people to the reserved work. Field crews bid
   first for nearby hands but cannot spend shifts reserved for earlier
   deadlines. One load can serve meals, refill the reserve and clear a plot.
   Use the largest crew request for those jobs, not their sum.
5. `town/roster.py` checks tools, stamina, retirement and projected returns.
   The first complete batch has a seasonal deadline. The rest of the
   service order uses the pantry clock, with at least one lead to work.
   Reserve a return before quoting the next trip in the same frame.

Before harvest, if the stores have no batch but the crop at capacity could
supply one after planting seed, add its recipe stamina to one qualified
field shift. A wild trip must leave time for both the cut and that batch
by the close of the harvest's opening season. The same person can do both.
This is a time reservation, not credit for a future harvest.

`town/trips.py` estimates walking, handling, food on the road and recharge.
Use the observed crossing, its reverse or a distance estimate. For wild
food, compare the cost with the returning load at projected freshness.
For planned local field work, don't charge the same walk twice. `tend`
quotes the extra growth before harvest, not all the empty space on a plot.

## Follow a load

Cut grain waits in the field. A hauler delivers to a raw bin, never to the
processing chest as a fallback. Only a processor with an order brings raw
input into a kitchen. In `Buffers.reserve`, leave space for pending work,
intermediate stacks, finished output and wild food. Split whole bakes
between chests. Protect one shared seed bank.

At season close, compare actual baking with ongoing demand. If the town is
behind, below the edible lead and above a season of convertible stock,
`Farm.resize` prices extra workspaces. Keep enough raw bins for planting
and the reserve. Drain a spare bin and wait for transfers to finish before
turning it into a workspace. Nearby stations can serve several chests.

`fields waiting` is cut but not yet delivered. `extra` is raw stock in
bins. `moved` is internal transfer. Compare `stage need` with `crew`, then
`ready` (timely hands) with `equipped` (tool holders). A large `order` is
not a completed bake. `stalled=1` compares the **closing** convertible
stock with the season budget and looks for zero baking over the season.
It doesn't tell you when the last input arrived.

## Births and towns

A free adult at home can offer food for a child. A failed check holds for
the rest of that tick's action frame. Read `no-raise` in this order:

- **Stock:** leave `RESERVE_YEARS` (one crop cycle) after the offer.
  The offer itself must be edible now and leave `ready` intact.
- **Flow:** `net` must cover `need`: growing children, reserve upkeep and
  any gap between recent meals and today's budget. `FLOW_YEARS` spans one
  child age band. Don't extrapolate a startup deposit over less than a year.
- **Labor:** `after_birth` must be nonnegative. Check the crop as children
  grow, the smallest crew before the new child can work, nearby land and
  the parent's return trip. Adults work from age 16 until 55 (rules §18).

`town/lineage.py` checks the next childhood at each retirement. Count
children reaching working age that day first. Compare `coverage minimum`
with `required`, then check the last qualified hand for each recipe.
A short town requests a settler. The sending town must still cover its
own shifts. The faction has one founding stone. Match a newborn to the
successful offer, not the location of registration.

`town/founding.py` looks for a blocked plot or kitchen order and a failed
net delivery check. A new site needs starter soil near its pantry. Reserve
the site and send carriers with tools, kits for two stores, stations, seed
and provisions. A settler joining an existing town needs no new buildings.
Both kinds of trip use the same cache. At `depart`, compare opening stock
plus receipts minus meals and expiry with the cache before loading.

Only `found` or `join` moves the party to the receiving town. A failed
walk to the site, build or annex cancels the shipment. Release its claim,
let outstanding actions finish and replan at home. No automatic rollback
of spent materials or completed buildings. `ALARM` is on standard output;
`--strict` turns it into a stop for development.

## Compare costs

`timing` covers the season and `timing_final` the whole faction run. Time
includes decoding and sending, not blocking receive. `ms_avg` divides by
world ticks, including skipped ticks. `ms_worst` is the slowest decision
interval, not a percentile. `touched` sums distinct slots per interval
and divides by world ticks. Compare it with population at the same time.
Redirected decisions use a background writer with one season in flight.
Exit waits for the last batch, even for a partial season.
