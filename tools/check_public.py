"""Check publishable files or the patches and messages reachable from all refs."""

import argparse
from pathlib import Path
import re
import subprocess
import sys


TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
ITEMS = set((TOOLS / 'items.txt').read_text().split()) - {'founding_stone'}
LITERAL = re.compile(r'''(['"])(?:''' + '|'.join(map(re.escape, ITEMS)) + r''')(?=\1|\s+[\d{])''')
KEY = re.compile(r'(?:lk|pk)_[a-z0-9]{8,}', re.I)


def rules():
    yield re.compile(r'/(?:Users|home)/|[a-z]:\\', re.I), 'use a repository-relative path'
    yield re.compile(r'secrets[/\\]', re.I), 'use an environment variable, not a private file'
    yield KEY, 'remove the credential and rotate it if real'
    private = TOOLS / 'private-terms.txt'
    if private.is_file():
        for term in private.read_text().splitlines():
            if term.strip():
                pattern = r'(?<![a-z0-9])' + re.escape(term.strip()) + r'(?![a-z0-9])'
                yield re.compile(pattern, re.I), 'replace the private name with a game term'


def tree():
    files = subprocess.check_output(['git', 'ls-files', '-co', '--exclude-standard', '-z'], cwd=ROOT)
    for name in files.decode(errors='surrogateescape').split('\0'):
        path = ROOT / name
        if not name or (not path.exists() and not path.is_symlink()):
            continue
        yield '', name, 1, name
        if path.is_symlink():
            yield '', name, 1, str(path.readlink())
        elif path.is_file():
            with path.open(errors='replace') as stream:
                for number, line in enumerate(stream, 1):
                    yield '', name, number, line


def history():
    """Check each line where it entered history. Exclude Git authorship metadata."""
    command = ['git', 'log', '--all', '--root', '-m', '-p', '--no-color', '--no-ext-diff',
               '--no-renames', '--format=%x00%h%n%B']
    with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, text=True, errors='replace') as log:
        for line in log.stdout:
            if line.startswith('\0'):
                commit = line[1:].strip() + ':'
                name = 'commit-message'
                number = 1
            elif line.startswith('diff --git '):
                name = None
            elif name == 'commit-message':
                yield commit, name, number, line
                number += 1
            elif not name and line.startswith('+++ b/'):
                name = line[6:].rstrip()
                yield commit, name, 1, name
            elif name and line.startswith('@@ '):
                number = int(line.split('+', 1)[1].split()[0].split(',')[0])
            elif name and line.startswith(('+', ' ')):
                if line.startswith('+'):
                    yield commit, name, number, line[1:]
                number += 1
        if log.wait():
            raise SystemExit('git log failed')


def check(lines):
    patterns = list(rules())
    failed = False
    for commit, name, number, line in lines:
        location = f'{commit}{KEY.sub("[redacted]", name)}:{number}'
        for pattern, advice in patterns:
            if pattern.search(line):
                print(f'{location}: {advice}')
                failed = True
        if name.startswith('governor/') and LITERAL.search(line):
            print(f'{location}: resolve item names from /api/content')
            failed = True
    return int(failed)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--history', action='store_true', help='scan git log -p instead of local files')
    sys.exit(check(history() if parser.parse_args().history else tree()))
