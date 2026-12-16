# What we learned in training

**Measured** means a result for the specified runs. **Observed** means a
particular log entry or diagnostic run. **Hypothesis** marks a possible
explanation, not a result. A good seed isn't a guarantee about a new map.

## Reproduce the comparisons

Use Python 3.11 and `lociv` 0.2.4 with the [training setup](../README.md#quickstart).
For each **Measured** result, check out the stated commit and run this
command from its root. Set `years` and the seed list as stated in the
result. Each run starts with one founder. No saved worlds or policy changes
partway through a run count as scores.

```sh
years=60
for seed in 1 2 3; do
  python3 -m governor --train --years "$years" --seed "$seed" >"season-$seed.log" 2>"jobs-$seed.log"
done
```

Read `population` at the named year and `final` at the end. Use differences
between cumulative counts for a span of years. Earlier commits may stop on
an alarm. A diagnostic switch during play is marked **Observed** below;
the command above does not reproduce such a switch.

## Wild food and the first children

**Measured** · Seeds 1–3, in order. With `e74c22c` the town saved up for a
whole childhood. At year 30 there were **2 / 2 / 3** alive. With `b5639dc`
it kept a reserve and checked whether deliveries could feed another child.
At 30 there were **3 / 4 / 3** alive. Changing the birth test helped on
two seeds. Wild food alone still supported only a handful in these runs.

**Measured** · Seeds 1–3, alive after 60 years each:

| Commit | Main source or reserve | Seed 1 | Seed 2 | Seed 3 |
| --- | --- | ---: | ---: | ---: |
| `b5639dc` | Wild food | 2 | 5 | 5 |
| `252891c` | Fields, meals held as bread | 10 | 19 | 15 |
| `47a326b` | Fields, reserve held as grain | 53 | 83 | 70 |

**Measured** · `b5639dc`, seed 1, 60 years. In years 50–60 the pantry covered the
reserve and offer at every season close, yet the town had no births.
Deliveries averaged 16,083 nutrition per season against 26,686 in meals.

## Keep grain. Bake what the pantry needs.

**Measured** · `252891c` versus `47a326b`, seeds 1–3, 60 years. During
years 50–60 the combined unexplained loss from edible stores fell from
**135.8% to 15.6%** of meal value. To repeat the calculation, sum the
`food` rows after year 50 through 60 across all seeds:

```text
loss = delivered - withdrawn - pantry_meals - change in edible store
share = sum(loss) / sum(consumed)
```

Use the year-50 `store` as the opening value. `consumed` includes packs.
The bread reserve lost more nutrition than everyone ate by this measure.
It includes stack merging and ledger error, not just rot. It says nothing
about raw stock lost before baking.

**Hypothesis** · Bread spoiling faster than grain explains part of the gap.
The two commits also changed when the kitchen worked. To isolate rot,
compare identical receipts held for the same time at each recipe stage.

## A full kitchen can stop feeding people

**Observed** · `672cbc2`, seed 2, year 152: a hauler with no free bin
could put raw crop straight into the kitchen. The chest had 5,682 raw
units and 390 intermediate units. Even perfectly packed, they needed all
16 slots. The season had 1,680 full refusals and no baking, despite
30,992,000 convertible nutrition. The faction died out at 152.87.

**Measured** · Seed 2, 160-year attempts. `945ec55` let processors pull
only batches with room for their output. At 152 it baked 4,038 units with
no full refusals. It finished at **353 alive**, against extinction on
`672cbc2`. There was a cost elsewhere: at the year-120 checkpoint, seeds
1–3 went from **131 / 422 / 294** to **122 / 317 / 214**. Use 120 years
for seeds 1 and 3. Seed 1 lost
one person to starvation on `945ec55`. Several rules changed together.

**Observed** · A discarded approach (`a569de0`) let every store process
food. Seed 2 reached 620 at 160 but still logged 60,014 full refusals.
Seed 1 died out at 61.79. Its reapers sometimes counted the walk both in
measured throughput and in the trip price. That loss doesn't isolate
the effect of more kitchens. We kept bins separate from workspaces.

## Working slots can limit births

**Observed** · `3ce8461`, seed 3, tick 780126: the pantry gap called for
47 bakes. The one chest admitted 16 and no milling. At years 130–135
there were no births. Separate trials with a second fire, more tools or
more crew still had no births. Pretending one chest had twice the room
produced 6,204 full refusals. The fire wasn't the missing slot.

**Observed** · In a diagnostic run on seed 3, expansion from `65e897e`
was enabled only after year 130 on the earlier plan. A second workspace
opened at tick 782126. The first birth offer followed at 782548; 21 births
were recorded by 135. A later wild trip cost a daughter town a life.
This is evidence for converting an empty bin, not for ignoring trip costs.

**Measured** · From founding, seeds 1–3. At 160, `3ce8461` reached
**237 / 273 / 305** in 160-year runs. `65e897e` reached **237 / 316 / 351** at
160 and **337 / 360 / 400** at 200 in 200-year runs, with no starvation.
At 120 seeds 2 and 3 were smaller on the later commit. Early growth and
survival at 200 are different tests.

## A shift needs someone who can get back

**Observed** · Seed 3, `65e897e` through year 190, then `261f866`:
at year 198.5 a daughter town counted two reapers and two equipped
millers. They were the same two people, and only one was working locally.
That person milled half a batch, hauled, then left for a birth offer.
The annual balance was positive. The kitchen missed the close at 198.75.
A balance in hours can't say who has the tool and will be home in time.

**Observed** · An overcorrection (`9fdc8ce`, seed 1) held a reaper back
at tick 20643 for a batch without enough ingredients above the seed bank.
Later, rejecting small loads left 2,168 cut units waiting at tick 294000.
The town died out at 50.53. The planner no longer reserves an actual craft
without inputs or charges planned local harvests like optional wild trips.

**Observed** · `6c45d6f`, seed 5, tick 27000: the founder had 20,800
convertible against a season of 12,632 and no bake. The second load landed
at 26852. Continuing just past the alarm in a diagnostic run gave a first
bake at 27361. This was a late batch, not proof of a permanent deadlock.

**Measured** · `6c45d6f` versus `115f02c`, 10 years, seeds 1–6. On seed 5
the earlier run stopped at 4.50. Reserving stamina for the first recipe
chain alongside the harvest moved the first bake before the close, to tick
26757. Seed 5 reached 10 with three alive. Seeds 1–3 and 6 finished both
runs at **2 / 3 / 3 / 3**. Seed 4 ended at 5.62 in both, cause unknown.
These are ordinary training worlds, not a test of every map size.

## A daughter needs a next generation

**Observed** · `6ae46cc`, seed 1: town 2 was founded at 81.21. It baked
but never raised a child. Labor and net food each passed at times, never
together. By 101 the founders had died or retired. The town had 1,325 raw
units and nobody to turn them into meals.

**Observed** · `6c45d6f`, seed 1: a childhood forecast prompted a settler
order at tick 663751. The arrival raised coverage to four hands for four
required. At 160 that town had 42 people, including 39 local births over
its lifetime, five arrivals after founding and five deaths. The faction
had four towns, not the five that `7a807c8` reached at 160. Relief and
founding compete for one cache. The logs don't prove which later site or
load test blocked a fifth town.

## A burst of births has a long tail

**Measured** · `6c45d6f`, seed 3, 200-year attempt. Births rose from 143
at 80 to 578 at 100: **435 births in 20 years**. Between 140 and 160
there were 96 births, 300 deaths from old age and 10 from starvation.
Population fell from 660 to 446. At 172.75 the first town reported zero
hands and no bake. The run stopped. See the [three-seed results](../README.md#how-far-does-it-get).

**Hypothesis** · Taking every affordable birth immediately groups future
retirements and deaths. Old age is concentrated around 65 (game rules §16).
The totals don't identify individual birth cohorts. Test a steadier birth
schedule against the same harvests and count missing shifts as well as
deaths. See the [roadmap](ROADMAP.md).

## Playing past the alarm

**Measured** · `64f1e0f`, `lociv` 0.2.4,
`python3 -m governor --train --years 200 --seed 3`. The faction matched
`6c45d6f` at 120 and 160 (643 and 446 alive). At 172.75 the first town
raised the same alarm. This time play continued. At 200 there were **213
alive**, with 1,014 births, 672 old-age deaths and 130 starvation deaths.
The first town was empty. The other four had 53, 68, 42 and 50 people.

**Observed** · At 173.25 the first town reported 93 starvation deaths
that season and no survivors. Its stores still held 22,339,200 convertible
at 200. Reports continue for empty towns: all 110 `ALARM` lines were for
that one town, one per stalled season, not 110 separate town failures.
