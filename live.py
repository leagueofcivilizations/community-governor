"""Play a hosted live-clock world founded with `lociv join`.

Reads LOCIV_API_URL, LOCIV_WS_URL and LOCIV_PLAYER_KEY from the environment.
Uses permessage-deflate to save bandwidth and reconnects on transient drops
without discarding town state.
"""

import argparse
from contextlib import nullcontext
import json
import os
import sys
import time
from urllib.request import urlopen

from governor.content import Content
from governor.main import Governor
from governor.net import connection
from governor.obs import Observer, decision_log


def fetch_json(url):
    with urlopen(url, timeout=30) as reply:
        return json.load(reply)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--decisions', help='write decisions here instead of stderr')
    parser.add_argument('--strict', action='store_true', help='stop on a health or founding alarm')
    args = parser.parse_args()

    api = os.environ['LOCIV_API_URL'].rstrip('/')
    ws = os.environ['LOCIV_WS_URL']
    key = os.environ['LOCIV_PLAYER_KEY']

    content = Content(fetch_json(api + '/api/content'))
    health = fetch_json(api + '/api/health')
    start_tick = int(health.get('tick_count', 0))
    print(f'live connect tick={start_tick} year={start_tick / content.year:.2f}', flush=True)

    backoff = 2
    with open(args.decisions, 'a') if args.decisions else nullcontext(sys.stderr) as stream:
        with decision_log(stream) as log:
            gov = Governor(content, Observer(log, strict=args.strict), start_tick=start_tick, live=True)
            while True:
                try:
                    with connection(ws, compress=True) as client:
                        client.send({'type': 'auth', 'player_key': key, 'mode': 'faction',
                                     'options': ['events_now', 'stock', 'kinds:resource,building']})
                        backoff = 2
                        gov.play_live(client)
                        return 0
                except KeyboardInterrupt:
                    gov.report(gov.tick, final=True)
                    return 0
                except (ConnectionError, OSError) as err:
                    print(f'live disconnected: {err}; reconnecting in {backoff}s', flush=True)
                    time.sleep(backoff)
                    backoff = min(30, backoff * 2)
                    try:
                        tick = int(fetch_json(api + '/api/health').get('tick_count', gov.tick))
                        gov.tick = max(gov.tick, tick)
                    except OSError:
                        pass


if __name__ == '__main__':
    sys.exit(main())
