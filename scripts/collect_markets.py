"""Run with python -m scripts.collect_markets. Only completed events are eligible."""
import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from src.markets import MARKETS, SUMMARY, parse_summary


def collect(cache=None, limit=None):
    markets = json.loads(MARKETS.read_text()) if MARKETS.exists() else {}
    pending = {}
    for path in sorted((MARKETS.parent / 'archive').glob('????-??-??.json'), reverse=True):
        for row in json.loads(path.read_text())['rows']:
            event = str(row.get('_event_id'))
            if event.isdigit() and event not in markets and row.get('_is_final'):
                pending[event] = row

    def fetch(event):
        for attempt in range(3):
            try:
                if cache:
                    data = json.loads((cache / event).read_text())
                else:
                    time.sleep(.2)
                    response = requests.get(SUMMARY, params={'event': event}, timeout=12)
                    if response.status_code == 429:
                        time.sleep(30)
                    response.raise_for_status()
                    data = response.json()
                return event, parse_summary(data, pending[event])
            except requests.RequestException as exc:
                if attempt == 2:
                    print(event, exc)
                else:
                    time.sleep(2 ** attempt)
            except (ValueError, TypeError, KeyError, IndexError, OSError) as exc:
                print(event, exc)
                break
        return event, None

    initial = len(markets)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for event, result in pool.map(fetch, list(pending)[:limit]):
            if result:
                markets[event] = result
    if len(markets) > initial:
        temp = MARKETS.with_suffix('.tmp')
        # One event per line keeps incremental Git diffs small.
        temp.write_text('{\n' + ',\n'.join(
            json.dumps(k)+':'+json.dumps(v, separators=(',', ':')) for k,v in sorted(markets.items())
        ) + '\n}\n')
        temp.replace(MARKETS)
    print(f'{len(markets)} complete, {len(pending)+initial-len(markets)} still missing')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--cache', type=Path)
    parser.add_argument('--limit', type=int)
    collect(**vars(parser.parse_args()))
