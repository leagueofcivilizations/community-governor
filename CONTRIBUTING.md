# Contributing

Small fixes can go straight to a pull request. **Open an issue first** for
anything larger. Describe one problem in game terms. Which town, which
tick, what did its crew need, and what did it actually do? Keep the patch
small enough to test one explanation. Prefer removing a rule to adding one.

## Write for a player

Assume the reader knows the game and some Python. Use short sentences and
real terms: tick, crew, pantry, recipe. Refer to a version by git tag or
commit. Leave out internal project shorthand, personal identifiers and
private experiment labels.

Share the design, how this governor works and what we learned playing it.
Include failed runs, discarded ideas and why they were removed. Don't put
personal names outside git authorship, machine names, absolute or home
paths, credentials, connection frames or private files in a contribution.
Keep the discussion about this code. Don't describe or compare anyone
else's code or the internals of another project. Check excerpts, images,
filenames and commit messages too. Never paste an unedited traceback.

Label **every result**, including negative ones. Give the supporting
evidence next to it. Separate a proposed cause from the event you saw.

- **Measured** — numbers, commit, `lociv` version, seeds, years and the
  command to reproduce them. Say whether you started from one founder.
- **Observed** — something in a particular log, not a systematic test.
  Give the commit, seed, tick or year, town and a short, safe excerpt.
- **Hypothesis** — reasoning not yet tested. Say what would disprove it.

State where it works and where it fails. A stopped run is not a zero.
If the evidence changes what we know, update [FINDINGS.md](docs/FINDINGS.md)
in the same PR.

## Change the planner

- Keep Python 3.11 compatibility. Use only the standard library.
- Read items, tags and recipes from `/api/content`. Never select an item
  by a literal name. Only `founding_stone` is named by the protocol.
- No per-tick pass over all people. Use the due queue, events and periodic
  plans. Avoid polling for state already in results.
- Name every new constant. Explain why it exists and give its units.
  Prefer a calculation from the meal clock, receipts or a recipe.
- Put a small offline test next to the relevant cases in `tests/`.

## Check and compare

Run from the root of your checkout:

```sh
tools/install-hooks.sh
python3 tools/check_public.py
python3 -m unittest
```

The hook checks tracked and non-ignored local files before a push. Put any
extra private terms in `tools/private-terms.txt`, one per line. That file
is ignored. CI runs the same checks without the local list. The item list
in `tools/items.txt` is an offline snapshot of the `items[].key` field in
`lociv` 0.2.4. Refresh it from the catalog when the game adds items.
`python3 tools/check_public.py --history` audits reachable patches and
commit messages separately. A clean working tree does not clean history.

**Every behaviour change needs before and after tables.** Use the
[training setup](README.md#quickstart) and the same game build for both.
Run once on the base commit and again on the proposed commit:

```sh
python3 tools/bench.py --years 60
```

Paste both Markdown tables into the PR. The default is 60 years on seeds
1–3, from one founder each. The command uses up to two worlds at once;
don't start a second batch alongside it. `--port` sets the first of three
ports. Use a clean checkout for each result. Report any alarm, regression
or missing row, not just the best seed. Include a longer run or a failing
seed when the change targets a later event or a different world.
