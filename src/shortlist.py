"""Running theory records and pregame research priorities for a single slate."""
from math import sqrt
from statistics import mean

from src.archive import compute_edge_stats, enrich_graded_rows_with_streaks
from src.markets import market_data, quote_for, TEAM_IDS
from src.research import CATALOG, PRIMARY, matches, theory_samples

BREAK_EVEN = 11 / 21


def lower_bound(record):
    """Lower end of a two-sided 95% Wilson interval, excluding pushes."""
    n = record['wins'] + record['losses']
    if not n:
        return 0
    p, z = record['wins'] / n, 1.96
    return (p + z*z/(2*n) - z*sqrt(p*(1-p)/n + z*z/(4*n*n))) / (1 + z*z/n)


def eligible(record, minimum):
    return (record['wins'] + record['losses'] >= minimum
            and 10 * record['wins'] > 11 * record['losses'])


def profile(items, cutoff):
    forward = [r for r in items if r['_date'] > cutoff]
    quotes = [r for r in items if r.get('clv') is not None]
    verified = [r for r in forward if r.get('clv') is not None and not r['estimated']]
    return dict(overall=compute_edge_stats(items), last10=compute_edge_stats(items[-10:]),
                last25=compute_edge_stats(items[-25:]), forward=compute_edge_stats(forward),
                clv=round(mean(r['clv'] for r in quotes), 3) if quotes else None,
                quotes=len(quotes), estimated=sum(r['estimated'] for r in quotes),
                verified=len(verified),
                forward_clv=mean(r['clv'] for r in verified) if verified else None)


def priority(stats):
    # A single rule leads. Correlated matches never count as additional votes.
    fwd = stats['forward']
    enough = fwd['wins'] + fwd['losses'] >= 100
    demonstrated = (enough and lower_bound(fwd) > BREAK_EVEN and
                    eligible(stats['last25'], 25) and stats['verified'] >= 50
                    and stats['forward_clv'] > 0)
    base = fwd if enough else stats['overall']
    return (demonstrated, lower_bound(base), stats['last25']['roi_110'] or 0,
            stats['clv'] or 0)


def candidate(row, tags, prior, game, replay):
    codes = [code for code in tags if code in PRIMARY]
    if not codes:
        return dict(level='Unqualified', reason='No primary theory matches.')
    if len({tags[c] for c in codes}) != 1:
        return dict(level='Unqualified', reason='Primary theories point to opposite teams.')
    if not replay and (row.get('_ats_result') != 'PENDING' or row.get('_in_progress')
                       or not game.get('pregame')):
        return dict(level='Unqualified', reason='No upcoming pregame quote.')
    qualified = [c for c in codes if eligible(prior[c]['overall'], 50)]
    if not qualified:
        return dict(level='Unqualified', reason='No match with 50 decisions and positive ROI at −110.')
    if not replay:
        # The stored badge is locked. The live line must still meet the
        # under-15 condition for H15 to lead a shortlist entry.
        qualified = [c for c in qualified if c != 'H15' or
                     abs(game.get(tags[c]+'_spread') or 0) < 15]
        if not qualified:
            return dict(level='Unqualified', reason='The current line no longer qualifies for H15.')
    lead = max(qualified, key=lambda c: priority(prior[c]))
    stats, side = prior[lead], tags[lead]
    saved = row.get('_'+side+'_spread')
    latest = price = movement = None
    if not replay:
        if str(game.get(side+'_id')) != TEAM_IDS.get(row.get('_'+side+'_canonical')):
            return dict(level='Unqualified', reason='Team identity could not be confirmed.')
        latest, price = game.get(side+'_spread'), game.get(side+'_price')
        if latest is None or not saved or latest * saved <= 0:
            return dict(level='Unqualified', reason='Spread is unavailable or the favorite changed.')
        opening = game.get(side+'_open')
        if opening is not None:
            movement = latest - opening
    proven, bound, recent, clv = priority(stats)
    # Strong requires a current quote at least as good as the
    # locked handicap, at the same book and at the assumed cost or better.
    strong = (proven and not replay and latest >= saved and price is not None and price >= -110
              and game.get('provider') == row.get('_snapshot_provider') == 'DraftKings')
    return dict(level='Strong' if strong else 'Research', lead=lead, side=side,
                codes=codes, saved=saved, latest=latest, price=price, movement=movement,
                book=game.get('provider') if not replay else None,
                observed=game.get('observed') if not replay else None,
                order=[int(strong), bound, recent, clv, int(replay or latest >= saved),
                       -(movement or 0)])


def slate_report(store, date, rows, today, games):
    # July starts a new basketball season. Include today's finished games in
    # the counters, never in the prior used for ranking today's slate.
    year = int(date[:4]) - int(date[5:7] < '07')
    history = [(date, rows)]
    for day in store.archive_dates():
        if day != date and f'{year}-07-01' <= day < f'{year+1}-07-01' and day <= today:
            data = store.load_day(day, _skip_github=True)
            if data:
                history.append((day, data['rows']))
    enriched = enrich_graded_rows_with_streaks(history, slate=date)
    graded = [r for r in enriched if r['_date'] <= today and r['_ats_result'] in ('WIN','LOSS','PUSH')]
    markets = market_data(store)
    samples = theory_samples(graded, markets)
    theories, prior = [], {}
    for t in CATALOG:
        if not t['active']:
            continue
        code = t['code']
        items = samples[code]
        prior[code] = profile([r for r in items if r['_date'] < date], t['cutoff'])
        theories.append(dict(**t, **profile(items, t['cutoff']), prior=prior[code]))
    live = {str(g['event_id']): g for g in games if g.get('event_id')}
    replay = date < today
    insights = []
    for row in enriched:
        if row['_date'] != date:
            continue
        tags = {c: side for c, side in matches(row).items() if c in PRIMARY}
        game = live.get(str(row.get('_event_id')), {})
        insights.append(dict(tags=tags, days=[row['_away_days_since'], row['_home_days_since']],
            quotes={s: quote_for(row, markets, s) for s in ('away','home')},
            candidate=candidate(row, tags, prior, game, replay)))
    return dict(theories=theories, insights=insights, today=today, replay=replay,
                records_through=graded[-1]['_date'] if graded else None)
