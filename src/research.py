"""Daily tags and retrospective evaluation share the same side-selection code."""
from statistics import mean

from src.archive import (FROZEN_PATTERN_SPECS, enrich_graded_rows_with_streaks,
                         compute_edge_stats, GEN2_CUTOFF_DATE)
from src.markets import quote_for, market_data

# code, name, color, frozen rule index (or new experiment), explanatory text
RULES = (
    ('DC', 'Double-Confirm', '#284fb5', 0, 'Fade the higher-cover favorite with gap ≥15 and ATS margin ≤0 or >5.'),
    ('OH', 'Overhyped', '#87329f', 5, 'Fade the favorite when its cover rate leads by ≥20 points.'),
    ('H15', 'Hot under 15', '#006a60', None, 'Fade the higher-cover favorite laying under 15 after 2+ consecutive covers.'),
    ('BB', 'Bounce-back', '#a34308', 9, 'Track the higher-cover dog after an ATS loss.'),
    ('EQ', 'Exact tie', '#535b11', 10, 'Track the favorite when cover rates are equal.'),
    ('F60', 'Favorite ≥60%', '#006c92', None, 'Track the dog when the favorite has covered ≥60%, regardless of gap.'),
    ('CW', 'Chasing winner', '#b21c41', 11, 'Warning only. Flag the higher-cover dog after a cover.'),
    ('BM', 'Barbell', '#614331', 1, ''),
    ('PH', 'Paper Tiger home', '#704b85', 2, ''),
    ('PT', 'Paper Tiger', '#613438', 3, ''),
    ('BO', 'Blowout', '#915c00', 4, ''),
    ('NF', 'Non-tie favorite', '#415462', 6, ''),
    ('HF', 'Hot favorite', '#276633', 7, ''),
    ('HP', 'Hot pick', '#5945aa', 8, ''),
    ('T1', 'Tier-1 union', '#1b3952', 12, ''),
)
CATALOG = [dict(code=code, name=name, color=color, active=bool(info),
                description=info or FROZEN_PATTERN_SPECS[idx][0],
                cutoff=GEN2_CUTOFF_DATE if idx is not None else '2026-12-26')
           for code, name, color, idx, info in RULES]


def matches(r):
    spread = r.get('_market_spread')
    if (not spread or r.get('_pregame') is False or r.get('_avg_conf_num') is None
            or r.get('A Cover %') == 'N/A' or r.get('H Cover %') == 'N/A'
            or r.get('_a_cov_num') is None or r.get('_h_cov_num') is None):
        return {}
    side = r['_market_side']
    other = 'away' if side == 'home' else 'home'
    favorite = side if spread < 0 else other
    result = {}
    for code, _, _, idx, _ in RULES:
        if code == 'F60':
            if r['_'+favorite[0]+'_cov_num'] >= 60:
                result[code] = other if spread < 0 else side
        elif code == 'H15':
            if abs(spread) < 15 and FROZEN_PATTERN_SPECS[7][3](r):
                result[code] = other
        else:
            _, _, fade, predicate = FROZEN_PATTERN_SPECS[idx]
            if predicate(r):
                result[code] = other if fade else side
    return result


def slate_info(store, date, rows):
    if not rows:
        return []
    history = []
    for day in store.archive_dates():
        if day < date:
            data = store.load_day(day, _skip_github=True)
            if data:
                history.append((day, data['rows']))
    enriched = enrich_graded_rows_with_streaks(history + [(date, rows)], slate=date)
    markets = market_data(store) if any(r.get('_is_final') for r in rows) else {}
    return [dict(tags=matches(r), days=[r['_away_days_since'], r['_home_days_since']],
                 quotes={s: quote_for(r, markets, s) for s in ('away', 'home')})
            for r in enriched[-len(rows):]]


def closing_stats(rows):
    # Re-grade the identical side at close. Do not re-run the selection rules.
    results = []
    for row in rows:
        if row['_ats_margin'] is None:
            continue
        margin = row['_ats_margin'] - row['clv']
        results.append(dict(_ats_margin=margin,
            _ats_result='WIN' if margin > 0 else 'LOSS' if margin < 0 else 'PUSH'))
    return compute_edge_stats(results)


def research_stats(graded, markets):
    samples = {t['code']: [] for t in CATALOG}
    for r in graded:
        for code, side in matches(r).items():
            flip = side != r['_market_side']
            result = r['_ats_result']
            if flip:
                result = {'WIN': 'LOSS', 'LOSS': 'WIN'}.get(result, result)
            margin = r.get('_ats_margin')
            q = quote_for(r, markets, side) or {}
            samples[code].append(dict(_date=r['_date'], _ats_result=result,
                _ats_margin=-margin if flip and margin is not None else margin,
                price=r.get('_'+side+'_price'), **q))

    output = []
    for theory in CATALOG:
        items = samples[theory['code']]
        priced = [r for r in items if r.get('clv') is not None]
        actual = [r for r in items if r['price'] and r['_ats_result'] != 'PUSH']
        def profit(r):
            p = r['price']
            return (p/100 if p > 0 else -100/p) if r['_ats_result'] == 'WIN' else -1
        def average(key):
            return round(mean(r[key] for r in priced), 3) if priced else None
        output.append(dict(**theory, overall=compute_edge_stats(items),
            forward=compute_edge_stats([r for r in items if r['_date'] > theory['cutoff']]),
            quotes=len(priced), estimated=sum(r['estimated'] for r in priced),
            clv=average('clv'), movement=average('movement'),
            beat=compute_edge_stats([r for r in priced if r['clv'] > 0]),
            flat=compute_edge_stats([r for r in priced if r['clv'] == 0]),
            worse=compute_edge_stats([r for r in priced if r['clv'] < 0]),
            at_close=closing_stats(priced),
            toward=compute_edge_stats([r for r in priced if r['movement'] < 0]),
            away=compute_edge_stats([r for r in priced if r['movement'] > 0]),
            large_at_close=closing_stats([r for r in priced if abs(r['movement']) >= 2]),
            conference=compute_edge_stats([r for r in priced if r.get('conference')]),
            large_move=compute_edge_stats([r for r in priced if abs(r['movement']) >= 2]),
            actual_n=len(actual), actual_roi=round(100*mean(map(profit, actual)), 2) if actual else None))
    return output
