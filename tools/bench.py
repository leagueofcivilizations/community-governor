"""Run three fresh training worlds and print a paste-ready comparison table."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
SEEDS = (1, 2, 3)
CHECKPOINT = 20


def summarize(lines, years):
    population = {}
    final = timing = None
    alarms = 0
    for line in lines:
        kind, _, body = line.partition(' ')
        if kind == 'ALARM':
            alarms += 1
        if kind not in ('population', 'final', 'timing_final'):
            continue
        fields = dict(field.split('=', 1) for field in body.split())
        if kind == 'timing_final':
            timing = fields
        elif kind == 'final':
            final = fields
        else:
            population[float(fields['year'])] = fields['alive']
    if not final or not timing or (float(final['year']) < years[-1] and final['alive'] != '0'):
        raise ValueError('incomplete training output')
    population[float(final['year'])] = final['alive']
    alive = ['0' if year > float(final['year']) else population[year] for year in years]
    return [*alive, final['peak'], final['births'], final['deaths'], final['towns'],
            timing['ms_avg'], timing['ms_worst'], timing['touched'], str(alarms)]


def run(seed, years, port):
    command = [sys.executable, '-m', 'governor', '--train', '--seed', str(seed),
               '--years', str(years[-1]), '--port', str(port), '--decisions', os.devnull]
    result = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE, text=True, check=True)
    return summarize(result.stdout.splitlines(), years)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--years', type=int, default=60)
    parser.add_argument('--port', type=int, default=19560, help='first of three local ports')
    args = parser.parse_args()
    if args.years < 1:
        parser.error('--years must be positive')
    years = [*range(CHECKPOINT, args.years, CHECKPOINT), args.years]
    commit = subprocess.check_output(['git', 'rev-parse', '--short', 'HEAD'], cwd=ROOT, text=True).strip()
    if subprocess.run(['git', 'diff', '--quiet', 'HEAD', '--', 'governor'], cwd=ROOT).returncode:
        commit += '-dirty'
    columns = ['Commit', 'Seed', *(f'Alive {year}' for year in years), 'Peak', 'Births',
               'Deaths by cause', 'Towns', 'Mean ms/tick', 'Worst ms', 'People/tick', 'Alarms']
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = {seed: pool.submit(run, seed, years, args.port + index)
                for index, seed in enumerate(SEEDS)}
    rows = [[commit, str(seed), *job.result()] for seed, job in jobs.items()]
    for row in [columns, ['---'] * len(columns), *rows]:
        print('| ' + ' | '.join(row) + ' |')


if __name__ == '__main__':
    main()
