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
    def test_late_visible_omitted_session_aborts_before_later_signal(self):
        rows = [revision(1, 1, 10, 1), revision(3, 1, 10, 3),
                revision(4, 1, 10, 4), revision(2, 1, 10, 4)]
        seen = []
        with self.assertRaisesRegex(ValueError, "skips a visible session"):
            run_offline_backtests_with_audit(
                rows, currency="EUR", history_start=date(2020, 1, 1),
                sessions=[session(1), session(3), session(4)],
                signals=[lambda history, day: seen.append(day)])
        self.assertEqual(seen, [date(2020, 1, 1), date(2020, 1, 3)])

    def test_execution_decisions_explain_gap_and_later_fill(self):
        rows = [revision(1, 1, 10, 1), revision(2, 1, 10, 2),
                revision(3, 1, 10, 3)]
        rows[1] = Revision(rows[1].day, 1, 12, 10, "EUR", "valid",
                           rows[1].published_at, rows[1].first_available_at)
        result, = run_offline_backtests(
            rows, currency="EUR", history_start=date(2020, 1, 1),
            sessions=[session(1), session(2), session(3)],
            signals=[lambda history, day: True], initial_cash=100)
        first, second = result.execution_decisions
        self.assertEqual((first.signal_day, first.execution_day, first.outcome,
                          first.requested_quantity, first.sizing_price, first.execution_price),
                         (date(2020, 1, 1), date(2020, 1, 2),
                          "unaffordable_at_open", 10, 10, 12))
        self.assertEqual((second.outcome, second.requested_quantity), ("filled", 10))
        self.assertEqual(len(result.trades), 1)
        self.assertEqual(result.trades[0].day, date(2020, 1, 3))

    def test_execution_decisions_capture_zero_size_exit_and_noop(self):
        rows = [revision(d, 1, 10, d) for d in range(1, 5)]
        result, = run_offline_backtests(
            rows, currency="EUR", history_start=date(2020, 1, 1),
            sessions=[session(d) for d in range(1, 5)],
            signals=[lambda history, day: day.day in (1, 2)], initial_cash=5)
        self.assertEqual([d.outcome for d in result.execution_decisions],
                         ["insufficient_sizing_cash", "insufficient_sizing_cash", "already_at_target"])
        self.assertEqual(result.trades, ())

        result, = run_offline_backtests(
            rows, currency="EUR", history_start=date(2020, 1, 1),
            sessions=[session(d) for d in range(1, 5)],
            signals=[lambda history, day: day.day < 3], initial_cash=100)
        self.assertEqual([d.outcome for d in result.execution_decisions],
                         ["filled", "already_at_target", "filled"])
        self.assertEqual(result.execution_decisions[-1].requested_quantity, 10)
        self.assertEqual([trade.side for trade in result.trades], ["BUY", "SELL"])

    def test_overnight_publication_is_visible_before_next_open(self):
        first, second = session(1), session(2)
        cutoff = datetime(2020, 1, 2, 8, tzinfo=UTC)
        first = Session(first.day, first.opens_at, cutoff, first.closes_at)
        published = datetime(2020, 1, 2, 7, tzinfo=UTC)
        rows = [Revision(first.day, 1, 10, 10, "EUR", "valid", published, published),
                revision(2, 1, 10, 2)]
        seen = []
        def signal(history, day):
            seen.append((day, history[-1].close))
            return day == first.day
        results, audit = run_offline_backtests_with_audit(
            rows, currency="EUR", history_start=first.day, sessions=[first, second],
            signals=[signal])
        self.assertEqual(seen, [(first.day, 10), (second.day, 10)])
        self.assertEqual(audit[0].cutoff, cutoff)
        self.assertEqual(results[0].trades[0].day, second.day)

        late = cutoff + timedelta(microseconds=1)
        rows[0] = Revision(first.day, 1, 10, 10, "EUR", "valid", late, late)
        with self.assertRaises(ValueError):
            run_offline_backtests(rows, currency="EUR", history_start=first.day,
                                  sessions=[first, second], signals=[signal])

    def test_cutoff_at_next_open_rejected_before_signals(self):
        first, second = session(1), session(2)
        first = Session(first.day, first.opens_at, second.opens_at, first.closes_at)
        seen = []
        with self.assertRaisesRegex(ValueError, "chronology"):
            run_offline_backtests([], currency="EUR", history_start=first.day,
                                  sessions=[first, second],
                                  signals=[lambda history, day: seen.append(day)])
        self.assertEqual(seen, [])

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

    def test_late_available_correction_cannot_predate_its_session_close(self):
        first = session(1)
        early = first.closes_at - timedelta(seconds=1)
        available = session(2).cutoff
        rows = [revision(1, 1, 10, 1), revision(2, 1, 10, 2),
                revision(3, 1, 10, 3),
                Revision(first.day, 2, 10, 20, "EUR", "valid", early, available)]
        seen = []
        with self.assertRaisesRegex(ValueError, "unqualified MKD history"):
            self.run_replay(rows, [lambda history, day: seen.append(day)])
        self.assertEqual(seen, [first.day])

        # A correction published at the close and available later is valid.
        rows[-1] = Revision(first.day, 2, 10, 20, "EUR", "valid",
                            first.closes_at, available)
        seen.clear()
        self.run_replay(rows, [lambda history, day: seen.append(history[0].close)])
        self.assertEqual(seen, [10, 20, 20])

    def test_future_only_session_and_bad_metadata_rejected(self):
        rows = [revision(1, 1, 10, 2), revision(2, 1, 10, 2), revision(3, 1, 10, 3)]
        with self.assertRaises(ValueError):
            self.run_replay(rows, [lambda history, day: None])
        with self.assertRaisesRegex(ValueError, "metadata"):
            self.run_replay([Revision(date(2020, 1, 1), True, 10, 10, "EUR", "valid",
                                      datetime(2020, 1, 1), datetime(2020, 1, 1))],
                            [lambda history, day: None])
