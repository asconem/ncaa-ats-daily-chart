"""Postgame prices, keyed by ESPN event and team. Never feed these into picks."""
import json
import math
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
MARKETS = ROOT / 'data/markets.json'
TEAM_IDS = {t['canonical_name']: t['espn']['id']
            for t in json.loads((ROOT / 'config/d1_teams.json').read_text())}
SUMMARY = 'https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/summary'


def line(value):
    if str(value).upper() in ('PK', 'PICK', "PICK'EM"):
        return 0.0
    value = float(value)
    if not math.isfinite(value) or abs(value) > 100:
        raise ValueError('invalid line')
    return value


def price(value):
    if str(value).upper() in ('EVEN', 'EV'):
        return 100
    if value in (None, '', '--'):
        return None
    number = int(value)
    return number if abs(number) >= 100 else None


def parse_summary(data, row):
    header = data['header']
    comp = header['competitions'][0]
    if str(header['id']) != str(row['_event_id']) or not comp['status']['type']['completed']:
        raise ValueError('wrong event or unfinished')
    competitors = {c['homeAway']: c for c in comp['competitors']}
    ids = {s: str(c['id']) for s, c in competitors.items()}
    if set(ids.values()) != {TEAM_IDS[row['_away_canonical']], TEAM_IDS[row['_home_canonical']]}:
        raise ValueError('team mismatch')
    book = next((p for p in data.get('pickcenter') or []
                 if p['provider']['name'] == 'DraftKings'), None)
    if not book:
        raise ValueError('no DraftKings market')
    out = {'provider': book['provider']['name'], 'neutral': comp.get('neutralSite'),
           'conference': comp.get('conferenceCompetition'), 'teams': {}}
    for side in ('home', 'away'):
        team = competitors[side]['team']
        if str(book[side+'TeamOdds']['teamId']) != ids[side]:
            raise ValueError('odds team mismatch')
        quote = book['pointSpread'][side]
        item = {'league': (team.get('groups') or {}).get('slug')}
        for period in ('open', 'close'):
            item[period] = line(quote[period]['line'])
            item[period+'_price'] = price(quote[period].get('odds'))
        out['teams'][ids[side]] = item
    for period in ('open', 'close'):
        if sum(q[period] for q in out['teams'].values()) != 0:
            raise ValueError('inconsistent spreads')
    return out


def quote_for(row, markets, side):
    market = markets.get(str(row.get('_event_id')))
    team = TEAM_IDS.get(row.get('_'+side+'_canonical'))
    if not market or not row.get('_is_final') or team not in market['teams']:
        return None
    quote = market['teams'][team]
    spread = row.get('_'+side+'_spread')
    provider = row.get('_snapshot_provider')
    comparable = spread is not None and (not provider or provider == market['provider'])
    return {**quote, 'provider': market['provider'], 'conference': market['conference'],
            'neutral': market['neutral'], 'movement': quote['close'] - quote['open'],
            'clv': spread - quote['close'] if comparable else None,
            'estimated': not provider}


_cache = {}


def market_data(store):
    # Data-only commits skip deployment. Refresh the sidecar independently.
    key = (store.github_repo, bool(store.github_token))
    now = time.monotonic()
    stamp, previous = _cache.get(key, (-1000, None))
    if now - stamp < 300:
        return previous
    data = previous
    if store.github_token:
        try:
            response = requests.get(
                f'https://api.github.com/repos/{store.github_repo}/contents/data/markets.json',
                headers={**store._github_headers(), 'Accept': 'application/vnd.github.raw+json'},
                timeout=6)
            response.raise_for_status()
            data = response.json()
        except (requests.RequestException, ValueError):
            pass
    if data is None:
        data = json.loads(MARKETS.read_text()) if MARKETS.exists() else {}
    _cache[key] = now, data
    return data
