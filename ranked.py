"""Ranked entry point: play one ranked seat with this governor.

The seat's runner provides LOCIV_API_URL, LOCIV_WS_URL and LOCIV_PLAYER_KEY.
The game ends when the runner closes the world; that is a normal exit.
Alarms are logged and play continues (a crash forfeits a ranked game).
"""

import json
import os
import sys
from urllib.request import urlopen

from governor.content import Content
from governor.main import Governor
from governor.net import connection
from governor.obs import Observer, decision_log


def main():
    api = os.environ['LOCIV_API_URL'].rstrip('/')
    ws = os.environ['LOCIV_WS_URL']
    key = os.environ['LOCIV_PLAYER_KEY']
    # Never stop before the match does: the runner ends the game.
    years = int(os.environ.get('LOCIV_HORIZON_YEARS', '100')) + 5
    with urlopen(api + '/api/content', timeout=30) as reply:
        data = json.load(reply)
    print(f'ranked seat={os.environ.get("LOCIV_SEAT")} mode={os.environ.get("LOCIV_MODE")} '
          f'years={years}', flush=True)
    try:
        with connection(ws) as client:
            client.send({'type': 'auth', 'player_key': key, 'mode': 'faction',
                         'options': ['events_now', 'stock', 'kinds:resource,building']})
            # Decision logs help in training; in a match they only cost time.
            with open(os.devnull, 'w') as stream, decision_log(stream) as log:
                Governor(Content(data), Observer(log)).play(client, years)
    except ConnectionError as err:
        print(f'world ended the connection: {err}', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
