import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from quantedge.backtest import BacktestResult, Snapshot
from quantedge.mkd_backtest import Session
from quantedge.offline_fx import FXRevision, mark_to_eur, eur_mark_performance

UTC = timezone.utc


def session(day):
    opening = datetime(2020, 1, day, 9, tzinfo=UTC)
    return Session(opening.date(), opening, opening + timedelta(hours=9), opening + timedelta(hours=8))


def fx(day, revision, rate, available, *, base='EUR', quote='USD', quality='valid'):
    time = datetime(2020, 1, available, 18, tzinfo=UTC)
    return FXRevision(date(2020, 1, day), revision, base, quote, rate, quality, time, time)


class OfflineFXTests(unittest.TestCase):
    def setUp(self):
        self.sessions = [session(1), session(2), session(3)]
        self.result = BacktestResult((), tuple(Snapshot(s.day, 0, 1, 120) for s in self.sessions))

    def mark(self, rows, **kwargs):
        return mark_to_eur(self.result, self.sessions, rows, currency='USD', **kwargs)

    def test_revision_visibility_and_orientation(self):
        rows = [fx(1, 1, '1.2', 1), fx(1, 2, '2', 3),
                fx(2, 1, '0.5', 2, base='USD', quote='EUR')]
        marks = self.mark(rows)
        self.assertEqual([Decimal(m['equity_eur']) for m in marks], [Decimal(100), Decimal(60), Decimal(60)])
        self.assertEqual([m['fx_revision'].day.day for m in marks], [1, 2, 2])
        self.assertEqual(marks[0]['fx_revision'].revision, 1)

    def test_correction_is_visible_only_at_its_availability_cutoff(self):
        rows = [fx(1, 1, '1.2', 1), fx(1, 2, '2', 3)]
        marks = self.mark(rows)
        self.assertEqual([m['fx_revision'].revision for m in marks], [1, 1, 2])
        self.assertEqual([Decimal(m['equity_eur']) for m in marks],
                         [Decimal(100), Decimal(100), Decimal(60)])
        rows[-1] = fx(1, 2, '2', 3, quality='invalid')
        with self.assertRaisesRegex(ValueError, 'invalid or stale'):
            self.mark(rows)

    def test_missing_stale_invalid_and_ambiguous_fail(self):
        base = fx(1, 1, '1.2', 1)
        cases = [([], {}), ([base], {'max_age_days': 1}),
                 ([base, fx(2, 1, '0', 2)], {}),
                 ([base, fx(2, 1, '1', 2, quality='invalid')], {}),
                 ([base, fx(1, 1, '1.3', 1)], {}),
                 ([base, fx(1, 9, '0.8', 1, base='USD', quote='EUR')], {})]
        for rows, kwargs in cases:
            with self.subTest(rows=rows, kwargs=kwargs), self.assertRaises(ValueError):
                self.mark(rows, **kwargs)

    def test_eur_needs_no_rate_and_snapshot_alignment_is_required(self):
        marks = mark_to_eur(self.result, self.sessions, [], currency='EUR')
        self.assertTrue(all(m['equity_eur'] == '120' and m['fx_revision'] is None for m in marks))
        with self.assertRaises(ValueError):
            mark_to_eur(self.result, self.sessions[:-1], [], currency='EUR')

    def test_eur_performance_uses_first_cutoff_as_baseline(self):
        marks = self.mark([fx(1, 1, '1.2', 1), fx(2, 1, '2', 2)])
        metrics = eur_mark_performance(marks, self.result)
        self.assertAlmostEqual(metrics['total_return'], -0.4)
        self.assertAlmostEqual(metrics['max_drawdown'], 0.4)
        self.assertEqual(metrics['baseline_day'], self.sessions[0].day)
        self.assertEqual(metrics['end_day'], self.sessions[-1].day)
        self.assertFalse(metrics['paper_eligible'])
        self.assertEqual(eur_mark_performance(marks[:1], BacktestResult((), self.result.snapshots[:1]))['total_return'], 0)
        with self.assertRaisesRegex(ValueError, 'mismatch'):
            eur_mark_performance(marks[1:], self.result)

    def test_publication_order_rejected(self):
        row = fx(1, 1, '1', 1)
        bad = FXRevision(row.day, 1, row.base, row.quote, row.rate, 'valid',
                         row.published_at, row.published_at - timedelta(hours=1))
        with self.assertRaises(ValueError):
            self.mark([bad])
