import unittest
from datetime import date, datetime, timedelta, timezone

from quantedge.mkd_backtest import Session
from quantedge.offline_backtest import Revision, run_offline_backtests, run_offline_backtests_with_audit

UTC = timezone.utc


def session(day):
    opening = datetime(2020, 1, day, 9, tzinfo=UTC)
    return Session(opening.date(), opening, opening + timedelta(hours=9),
                   opening + timedelta(hours=8))


def revision(day, number, close, available_day, quality="valid"):
    available = datetime(2020, 1, available_day, 18, tzinfo=UTC)
    return Revision(date(2020, 1, day), number, 10, close, "EUR", quality,
                    available, available)


class OfflineBacktestTests(unittest.TestCase):
    def test_audit_records_only_selected_revisions_visible_at_each_cutoff(self):
        rows = [revision(1, 1, 10, 1), revision(1, 2, 20, 3),
                revision(2, 1, 10, 2), revision(3, 1, 10, 3)]
        kwargs = dict(currency="EUR", history_start=date(2020, 1, 1),
                      sessions=[session(1), session(2), session(3)],
                      signals=[lambda history, day: True])
        results, audit = run_offline_backtests_with_audit(rows, **kwargs)
        self.assertEqual(results, run_offline_backtests(rows, **kwargs))
        self.assertEqual([a.day for a in audit], [date(2020, 1, d) for d in (1, 2, 3)])
        self.assertEqual([a.cutoff for a in audit], [session(d).cutoff for d in (1, 2, 3)])
        self.assertEqual([a.revisions[0].revision for a in audit], [1, 1, 2])
        self.assertEqual([len(a.revisions) for a in audit], [1, 2, 3])
        self.assertTrue(all(r.first_available_at <= a.cutoff and r.published_at <= a.cutoff
                            for a in audit for r in a.revisions))

    def run_replay(self, rows, signals):
        return run_offline_backtests(rows, currency="EUR", history_start=date(2020, 1, 1),
                                     sessions=[session(1), session(2), session(3)], signals=signals)

    def test_revision_only_visible_after_availability_and_shared_by_strategies(self):
        rows = [revision(1, 1, 10, 1), revision(1, 2, 20, 3),
                revision(2, 1, 10, 2), revision(3, 1, 10, 3)]
        observed = [[], []]
        def strategy(index):
            def signal(history, day):
                observed[index].append((day, history[0].close))
                return day == date(2020, 1, 1)
            return signal
        first, second = self.run_replay(rows, [strategy(0), strategy(1)])
        self.assertEqual(observed[0], observed[1])
        self.assertEqual([v for _, v in observed[0]], [10, 10, 20])
        self.assertEqual(first, second)
        self.assertEqual(first.trades[0].day, date(2020, 1, 2))

    def test_invalid_latest_revision_and_ties_fail_closed(self):
        base = [revision(1, 1, 10, 1), revision(2, 1, 10, 2), revision(3, 1, 10, 3)]
        for additional in ([revision(1, 2, 11, 2, "invalid")],
                           [revision(1, 1, 11, 2)]):
            with self.subTest(additional=additional), self.assertRaises(ValueError):
                self.run_replay(base + additional, [lambda history, day: None])

    def test_future_only_session_and_bad_metadata_rejected(self):
        rows = [revision(1, 1, 10, 2), revision(2, 1, 10, 2), revision(3, 1, 10, 3)]
        with self.assertRaises(ValueError):
            self.run_replay(rows, [lambda history, day: None])
        with self.assertRaisesRegex(ValueError, "metadata"):
            self.run_replay([Revision(date(2020, 1, 1), True, 10, 10, "EUR", "valid",
                                      datetime(2020, 1, 1), datetime(2020, 1, 1))],
                            [lambda history, day: None])
