import tempfile
import unittest

from src.archive import ArchiveStore
from src.shortlist import candidate, profile, slate_report
from tests.test_research import ROW

PENDING = dict(ROW, _ats_result='PENDING', _is_final=False, _snapshot_provider='DraftKings')
GAME = dict(event_id='1', pregame=True, home_id='150', home_spread=7.5,
            home_open=8.5, home_price=-110, provider='DraftKings')


def history(n, verified=True):
    return [dict(_date='2027-01-02', _ats_result='LOSS' if i % 4 == 0 else 'WIN',
                 clv=0.5, estimated=not verified) for i in range(n)]


def evaluate(n=100, verified=True, **game):
    stats = profile(history(n, verified), '2026-12-23')
    return candidate(PENDING, {'DC':'home'}, {'DC':stats}, {**GAME, **game}, False)


class ShortlistTests(unittest.TestCase):
    def test_forward_gate_and_prices(self):
        self.assertEqual(evaluate(49)['level'], 'Unqualified')
        self.assertEqual(evaluate(99)['level'], 'Research')
        self.assertEqual(evaluate()['level'], 'Strong')
        self.assertEqual(evaluate(verified=False)['level'], 'Research')
        self.assertEqual(evaluate(home_price=-111)['level'], 'Research')
        self.assertEqual(evaluate(provider='Other')['level'], 'Research')
        worse = evaluate(home_spread=6.5)
        self.assertEqual((worse['level'], worse['saved'], worse['latest'], worse['movement']),
                         ('Research', 7.5, 6.5, -2.0))
        for change in [dict(home_spread=None), dict(home_spread=-4), dict(pregame=False),
                       dict(home_id='wrong')]:
            self.assertEqual(evaluate(**change)['level'], 'Unqualified')

    def test_recent_slump_or_wide_interval_blocks_strong(self):
        for items in [history(100) + [dict(_date='2027-01-03', _ats_result='LOSS')]*15,
                      history(100)]:
            if len(items) == 100:
                for item in items[:21]:
                    item['_ats_result'] = 'LOSS'
            prior = {'DC':profile(items, '2026-12-23')}
            self.assertEqual(candidate(PENDING, {'DC':'home'}, prior, GAME, False)['level'], 'Research')

    def test_no_double_count_or_conflicting_signals(self):
        prior = {code:profile(history(75), '2026-12-23') for code in ['DC','OH','EQ']}
        one = candidate(PENDING, {'DC':'home'}, prior, GAME, False)
        both = candidate(PENDING, {'DC':'home', 'OH':'home'}, prior, GAME, False)
        self.assertEqual(one['order'], both['order'])
        for tags in [{'DC':'home','EQ':'away'}, {'T1':'home'}, {}]:
            self.assertEqual(candidate(PENDING, tags, prior, GAME, False)['level'], 'Unqualified')

    def test_running_records_use_tracked_side_and_replay_excludes_later_results(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ArchiveStore(directory)
            store.save_day('2026-01-01', [ROW])  # prior season
            store.save_day('2026-12-10', [ROW]*60)
            store.save_day('2027-01-05', [dict(ROW, _ats_result='WIN')]*10)
            report = slate_report(store,'2027-01-01',[ROW],'2027-01-08',[])
            dc = report['theories'][0]
            self.assertEqual(dc['overall']['wins'],61)
            self.assertEqual(dc['last10']['losses'],10)
            self.assertEqual(dc['last25']['wins'],15)
            self.assertEqual(dc['forward']['graded_games'],11)
            self.assertEqual(dc['prior']['overall']['graded_games'],60)
            self.assertEqual(dc['prior']['forward']['graded_games'],0)
            self.assertEqual(report['insights'][0]['candidate']['level'],'Research')
            self.assertIsNone(report['insights'][0]['candidate']['latest'])
            empty = slate_report(store,'2027-01-08',[], '2027-01-08',[])
            self.assertEqual(empty['theories'][0]['overall']['wins'],60)
            self.assertEqual(empty['insights'],[])

    def test_same_day_updates_record_without_promoting_pending_game(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ArchiveStore(directory)
            store.save_day('2026-12-10', [ROW]*49)
            report = slate_report(store,'2027-01-01',[dict(ROW, _event_id='2'), PENDING],
                                  '2027-01-01',[GAME])
            self.assertEqual(report['theories'][0]['overall']['wins'],50)
            self.assertEqual(report['insights'][1]['candidate']['level'],'Unqualified')
