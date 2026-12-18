# Community Governor

**v0.1 alpha** · Python 3.11+ · standard library only · [MIT](LICENSE)

A town-based starter governor for League of Civilizations. The aim is a
program you can read in an afternoon, run from one founder and fork to try
your own ideas. It trains in local `lociv train` worlds, plays ranked
through `ranked.py` (see [Play ranked](#play-ranked)), and plays the hosted
live world through `live.py` (see [Play live](#play-live)).

The town asks how long the pantry will feed everyone. If it needs more
meals, it works backwards through the recipes. Should someone bake, bring
in a load, or cut the crop? That question belongs to the town. Each crew
gets a share of the work.

## How far does it get?

**Measured** · `6c45d6f` · `lociv` 0.2.4 · one fresh 200-year attempt per
seed. These are faction counts at the end of each year, not peaks. This
commit predates the alpha's alarm handling and first-batch change.

| Seed | Alive at 120 | Alive at 160 | Alive at 200 | What happened |
| ---: | ---: | ---: | ---: | --- |
| 1 | 142 | 259 | 384 | Seven towns; five starvation deaths by 200. |
| 2 | 533 | 685 | 582 | Peaked at 709. All deaths were from old age. |
| 3 | 643 | 446 | — | Stopped on a kitchen alarm at 172.75. |

**Observed** · On seed 3 the last complete `population` line at 172.50
reported 302 alive and 25 starvation deaths. At 172.75 the first town had
95 people, no available hands and enough ingredients for more than a
season, but baked nothing. The dash is a missing result, not extinction.

**Measured** · In a [separate alpha run](docs/FINDINGS.md#playing-past-the-alarm)
on `64f1e0f`, seed 3 reached 200 with 213 alive. The first town died out.
The other four kept playing. This does not fill the earlier table's gap.

To reproduce the table, run this loop in a checkout of `6c45d6f` after
the setup below. Read the `population` lines, including the last one if
the run stops early. Keep the two log streams separate.

```sh
for seed in 1 2 3; do
  python3 -m governor --train --years 200 --seed "$seed" >"season-$seed.log" 2>"jobs-$seed.log"
done
```

## Quickstart

Install `lociv` on macOS or Linux. Put it on `PATH` and check its version.
The reference for this release is 0.2.4. The installer fetches the current
build, so record your version when comparing results.

```sh
curl -fsSL https://get.leagueofcivilizations.com/install.sh | sh
lociv version
```

Get an access key: [leagueofcivilizations.com/play](https://leagueofcivilizations.com/play)
shows how (the game is in closed alpha). Training checks access online.
From the repository root, use a hidden prompt in Bash or Zsh. Don't put the value in your command history or in a file in this repo.

```sh
read -rs LOCIV_ACCESS_KEY
export LOCIV_ACCESS_KEY
python3 -m governor --train --years 60 --seed 1
```

Use `--port` if port 19560 is busy. The governor starts a fresh world and
stops it on exit, including Ctrl+C. There is no saved game to resume.
Run `python3 tools/bench.py` for a 60-year table on seeds 1–3. When done,
run `unset LOCIV_ACCESS_KEY`. For a first look without a key, run
`python3 -m unittest`. The tests need neither `lociv` nor a network.

## Play ranked

`ranked.py` plays one ranked seat. The match runner sets `LOCIV_API_URL`,
`LOCIV_WS_URL` and `LOCIV_PLAYER_KEY`; the governor plays until the runner
closes the world. Alarms are logged, never fatal: a crash forfeits a game.
To submit your fork, build the image with plain `docker build` and pass the
archive to `lociv submit`:

```sh
docker build --platform linux/amd64 -t my-gov .
docker save my-gov | gzip > my-gov.tar.gz
```

From `lociv` 0.2.5, `lociv practice -- python3 ranked.py` plays a full local
ranked set against the League boss, which is this governor at `6c45d6f`.

## Play live

`live.py` plays a hosted live-clock world founded with `lociv join`. It uses
`wss://` with `permessage-deflate`, tracks the world's live clock without
`step`/`done` frames, and reconnects on transient drops while keeping town
state in memory.

```sh
lociv join --json > join.json
LOCIV_API_URL=$(python3 -c 'import json; print(json.load(open("join.json"))["http_url"])') \
LOCIV_WS_URL=$(python3 -c 'import json; print(json.load(open("join.json"))["ws_url"])') \
LOCIV_PLAYER_KEY=$(python3 -c 'import json; print(json.load(open("join.json"))["player_key"])') \
python3 live.py --decisions live-decisions.log
```

## Principles

- **The town decides.** Crews carry out the plan. A person finishes a job
  and asks for the next one.
- **Fix the flow, not the person.** If the kitchen is full, change how it
  orders ingredients before giving every hauler another rule.
- **Read the recipes.** Get items, tools and costs from `/api/content`.
  The starter planner follows a single-input chain from an annual crop.
- **Fast from day one.** Wake people on results, events or deadlines.
  Don't visit everyone each tick.
- **Easy to see inside.** Log why a job starts, what each crew produces
  and how much time decisions take.

## Follow a tick

Start at `Governor.play` in [main.py](governor/main.py). All packages are
under `governor/`.

| Package | Job |
| --- | --- |
| `net` | Start training, read the catalog and exchange WebSocket frames. |
| `content` | Turn item keys into IDs and trace recipes back to a crop. |
| `world` | Update the map, fields, pantries and packs from events and results. |
| `town` | At meal time or when plans change, price food, shifts, births and journeys. |
| `people` | Pop only the people due to act from a queue. |
| `jobs` | Resume a job until it yields an action, a wake tick or a wait. |
| `obs` | Record decisions, seasonal health and timing. |

Send the actions together, then `done`. If nothing needs attention yet,
sleep until the next deadline or news from the world.

## Read a run

Standard output has seasonal summaries. Decisions go to standard error
unless you pass `--decisions jobs.log`. Start with `population` and `final`.
Use `town=` to follow one pantry and `t=` to match a decision's `why=`.

- `food`: compare `store` (edible now) with `ready` (needed until the next
  batch). `convertible` is potential food, not a meal.
- `fields`, `stage`, `kitchen`: follow the crop from cut to hauled to baked.
- `labor`, `coverage`: compare today's crew with future staffing needs.
- `timing_final`: mean cost per tick, worst decision interval and people touched per tick.

`ALARM` means a kitchen missed a season of baking despite enough ingredients
at the close, or an expedition failed. Play continues. Use `--strict` to
stop on the first alarm while debugging.

[Inside the planner](docs/internals.md) · [Findings and dead ends](docs/FINDINGS.md)
· [Known issues and next experiments](docs/ROADMAP.md) · [Contributing](CONTRIBUTING.md)
