## What changed?

Link the issue for anything beyond a small fix. Which town decision or
job changed? What can still go wrong?

## Evidence

Label each result **Measured**, **Observed** or **Hypothesis**. Give the
commit, game version, seed, years and command. Remove private details from
excerpts. Update `docs/FINDINGS.md` if the evidence changes a finding.

For behaviour changes, paste both tables from `python3 tools/bench.py`
on seeds 1–3. Explain any regression or missing result.

### Before

### After

## Checks

- [ ] `python3 -m unittest`
- [ ] `python3 tools/check_public.py`
