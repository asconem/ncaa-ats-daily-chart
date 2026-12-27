import tempfile
import unittest
from copy import deepcopy
from src.archive import ArchiveStore
from src.markets import parse_summary, quote_for
from src.research import CATALOG, matches, research_stats, slate_info

ROW = dict(Away='Kansas', Home='Duke', _event_id='1', _market_side='away',
           _away_canonical='University of Kansas', _home_canonical='Duke University',
           _a_cov_num=60, _h_cov_num=45, _avg_conf_num=15, _ats_pm_num=0,
           _away_spread=-7.5, _home_spread=7.5, _market_spread=-7.5,
           _is_final=True, _ats_result='LOSS', _ats_margin=-2.5, _date='2027-01-01')


def summary():
    comp = dict(status={'type': {'completed': True}}, competitors=[
        dict(id='150', team={}, homeAway='away'), dict(id='2305', team={}, homeAway='home')])
    book = dict(provider={'name': 'DraftKings'}, homeTeamOdds={'teamId':'2305'},
                awayTeamOdds={'teamId':'150'}, pointSpread={
        'home': {'open': dict(line='+1.5', odds='-110'), 'close': dict(line='-6.5', odds='-105')},
        'away': {'open': dict(line='-1.5', odds='-110'), 'close': dict(line='+6.5', odds='-115')}})
    return dict(header=dict(id='1', competitions=[comp]), pickcenter=[book])


class TheoryTests(unittest.TestCase):
    def test_unique_and_multi_match(self):
        self.assertEqual(len(set(t['color'] for t in CATALOG)), len(CATALOG))
        self.assertEqual(len(set(t['code'] for t in CATALOG)), len(CATALOG))
        tags = matches(dict(ROW, _pick_streak=2))
        for name in ('DC','F60','H15'):
            self.assertEqual(tags[name], 'home')
        self.assertNotIn('H15', matches(dict(ROW, _market_spread=-15, _pick_streak=2)))
        self.assertNotIn('DC', matches(dict(ROW, _ats_pm_num=5)))
        self.assertEqual(matches(dict(ROW, _pregame=False)), {})
        self.assertEqual(matches(dict(ROW, _market_spread=None)), {})
        self.assertEqual(matches(dict(ROW, **{'A Cover %':'N/A'})), {})

    def test_opposite_sides(self):
        tags = matches(dict(ROW, _h_cov_num=60, _avg_conf_num=0))
        self.assertEqual((tags['EQ'], tags['F60']), ('away', 'home'))

    def test_postgame_and_flipped_identity(self):
        markets = {'1': parse_summary(summary(), ROW)}
        self.assertIsNone(quote_for(dict(ROW, _is_final=False), markets, 'away'))
        q = quote_for(ROW, markets, 'home')
        self.assertEqual((q['clv'], q['movement'], q['close_price']), (1,8,-115))
        self.assertTrue(q['estimated'])
        self.assertIsNone(quote_for(dict(ROW,_snapshot_provider='Other'), markets, 'home')['clv'])
        self.assertEqual(quote_for(ROW, markets, 'away')['clv'], -1)
        stats = research_stats([dict(ROW, _home_price=-125)], markets)[0]
        self.assertEqual(stats['beat']['wins'],1)
        self.assertEqual(stats['actual_roi'],80)
        self.assertEqual(stats['forward']['wins'],1)

    def test_reject_bad_markets(self):
        for change in ('event', 'team', 'line', 'final'):
            data = summary()
            if change == 'event':
                data['header']['id'] = '2'
            if change == 'team':
                data['pickcenter'][0]['homeTeamOdds']['teamId'] = '150'
            if change == 'line':
                data['pickcenter'][0]['pointSpread']['home']['close']['line'] = '-5'
            if change == 'final':
                data['header']['competitions'][0]['status']['type']['completed'] = False
            with self.assertRaises(ValueError):
                parse_summary(data, ROW)

    def test_pending_uses_only_prior_days(self):
        with tempfile.TemporaryDirectory() as path:
            store = ArchiveStore(path)
            win = dict(ROW, _ats_result='WIN', _ats_margin=1)
            for day in ('2027-01-01','2027-01-03','2027-01-07'):
                store.save_day(day, [win])
            pending = dict(ROW, _ats_result='PENDING', _is_final=False)
            original = deepcopy(pending)
            self.assertNotIn('H15', slate_info(store, '2027-01-03', [pending])[0]['tags'])
            info = slate_info(store, '2027-01-06', [pending])[0]
            self.assertIn('H15', info['tags'])
            self.assertEqual(info['days'], [3,3])
            self.assertEqual(pending, original)

    def test_observations_cannot_be_overwritten_or_invented(self):
        with tempfile.TemporaryDirectory() as path:
            store = ArchiveStore(path)
            old = dict(ROW, _snapshot_at='first', _away_price=-109, _pregame=True)
            store.save_day('2027-01-01', [old])
            fresh = dict(ROW, _snapshot_at='second', _away_price=-120, _pregame=False)
            saved = store.merge_and_save_day('2027-01-01',[fresh])[0]
            self.assertEqual((saved['_snapshot_at'],saved['_away_price'],saved['_pregame']),('first',-109,True))
            store.save_day('2027-01-02', [ROW])
            self.assertNotIn('_snapshot_at', store.merge_and_save_day('2027-01-02',[fresh])[0])

    def test_pregame_price_requires_matching_spread(self):
        from src.espn_scraper import spread_quotes
        book = summary()['pickcenter'][0]
        del book['homeTeamOdds']
        result = spread_quotes(book, 'home', -6.5)
        self.assertEqual(result, {'home_open':1.5, 'home_open_price':-110, 'home_price':-105})
        self.assertIsNone(spread_quotes(book, 'home', -5.5)['home_price'])

    def test_regrade_at_close_preserves_selection(self):
        from src.research import closing_stats
        result = closing_stats([dict(_ats_margin=0.5, clv=1), dict(_ats_margin=1, clv=1)])
        self.assertEqual((result['losses'],result['pushes']), (1,1))

    def test_warning_only_dog_has_no_public_badge(self):
        dog = dict(ROW, _market_spread=7.5, _pick_streak=1)
        self.assertNotIn('CW', matches(dog))
        self.assertNotIn('CW', [t['code'] for t in CATALOG])
