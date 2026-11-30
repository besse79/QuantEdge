import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from quantedge.backtest import Bar
from quantedge.mkd_backtest import OpeningEvidence, Session, run_mkd_backtest, run_mkd_backtests

def session(day):
    return Session(date(2026,11,day), datetime(2026,11,day,9,tzinfo=timezone.utc),
                   datetime(2026,11,day,22,tzinfo=timezone.utc),
                   datetime(2026,11,day,17,tzinfo=timezone.utc))

class MKDBacktestTests(unittest.TestCase):
    def setUp(self):
        self.sessions = [session(16), session(17)]
        self.args = dict(instrument_id="test", provider="test", currency="EUR",
                         history_start=date(2026,11,1), sessions=self.sessions,
                         initial_cash=100, sizing="execution_open")

    @patch("quantedge.mkd_backtest.load_history")
    def test_default_sizing_is_fixed_at_signal_cutoff_for_both_entry_points(self, load):
        first, second = self.sessions
        first_bar, second_bar = Bar(first.day, 10, 10), Bar(second.day, 12, 12)
        args = dict(self.args)
        args.pop("sizing")
        for multiple in (False, True):
            with self.subTest(multiple=multiple):
                load.side_effect = [(first_bar,), (first_bar, second_bar)]
                if multiple:
                    result, = run_mkd_backtests(None, signals=(lambda *_: True,), **args)
                else:
                    result = run_mkd_backtest(None, signal=lambda *_: True, **args)
                self.assertEqual(result.trades, ())
                self.assertEqual(result.snapshots[-1].cash, 100)

    @patch("quantedge.mkd_backtest.load_history")
    def test_opening_evidence_controls_fills_without_changing_signal_history(self, load):
        first, second = Bar(self.sessions[0].day, 10, 11), Bar(self.sessions[1].day, 20, 21)
        load.side_effect = [(first,), (first, second)]
        opening = self.sessions[1].opens_at
        seen = []
        result = run_mkd_backtest(None, signal=lambda h, d: seen.append(h) or True,
            opening_evidence={second.day: OpeningEvidence(25, opening, opening)}, **self.args)
        self.assertEqual((result.trades[0].price, result.trades[0].quantity), (25, 4))
        self.assertEqual(seen[-1][-1], second)
        self.assertEqual(result.snapshots[-1].equity, 84)

    @patch("quantedge.mkd_backtest.load_history")
    def test_opening_evidence_fails_closed_before_history_or_signals(self, load):
        s = self.sessions[1]
        good = OpeningEvidence(20, s.opens_at, s.opens_at)
        cases = [{}, {s.day: OpeningEvidence(20, s.opens_at, s.opens_at + timedelta(microseconds=1))},
                 {s.day: OpeningEvidence(20, s.opens_at - timedelta(seconds=1), s.opens_at)},
                 {s.day: OpeningEvidence(float('nan'), s.opens_at, s.opens_at)},
                 {s.day: OpeningEvidence(True, s.opens_at, s.opens_at)},
                 {s.day: OpeningEvidence(20, s.opens_at.replace(tzinfo=None), s.opens_at)},
                 {s.day: good, self.sessions[0].day: good}]
        seen = []
        for evidence in cases:
            with self.subTest(evidence=evidence), self.assertRaisesRegex(ValueError, "opening evidence"):
                run_mkd_backtest(None, signal=lambda *args: seen.append(args),
                                 opening_evidence=evidence, **self.args)
        load.assert_not_called()
        self.assertEqual(seen, [])

    @patch("quantedge.mkd_backtest.load_history")
    def test_independent_cutoffs_and_next_open(self, load):
        first = Bar(self.sessions[0].day, 10, 11)
        second = Bar(self.sessions[1].day, 20, 21)
        load.side_effect = [(first,), (Bar(first.day, 99, 99), second)]
        seen = []
        def signal(history, day):
            seen.append(history)
            return True
        result = run_mkd_backtest(None, signal=signal, **self.args)
        self.assertEqual(seen[0], (first,))
        self.assertEqual([c.kwargs["as_of"] for c in load.call_args_list],
                         [s.cutoff for s in self.sessions])
        self.assertEqual([(t.day,t.price,t.quantity) for t in result.trades],
                         [(second.day,20,5)])
        self.assertEqual(result.snapshots[0].equity,100)

    @patch("quantedge.mkd_backtest.load_history")
    def test_strategies_share_each_cutoff_and_execution_prices(self, load):
        first = Bar(self.sessions[0].day, 10, 11)
        second = Bar(self.sessions[1].day, 20, 21)
        load.side_effect = [(first,), (first, second)]
        seen = [[], []]
        def strategy(index):
            def decide(history, day):
                seen[index].append(history)
                return True
            return decide
        a, b = run_mkd_backtests(None, signals=(strategy(0), strategy(1)), **self.args)
        self.assertEqual(load.call_count, 2)
        self.assertEqual(seen[0], seen[1])
        self.assertIs(seen[0][0], seen[1][0])
        self.assertEqual(a, b)
        self.assertEqual(a.trades[0].price, 20)

    @patch("quantedge.mkd_backtest.load_history")
    def test_missing_session_aborts(self, load):
        load.return_value = (Bar(date(2026,11,15),10,11),)
        with self.assertRaisesRegex(ValueError,"missing qualified"):
            run_mkd_backtest(None, signal=lambda *_: True, **self.args)

    @patch("quantedge.mkd_backtest.load_history")
    def test_invalid_chronology_before_query(self, load):
        self.args["sessions"] = list(reversed(self.sessions))
        with self.assertRaises(ValueError):
            run_mkd_backtest(None, signal=lambda *_: True, **self.args)
        load.assert_not_called()

    @patch("quantedge.mkd_backtest.load_history")
    def test_future_later_session_rejected_before_any_signal_or_query(self, load):
        future_day = (datetime.now(timezone.utc) + timedelta(days=2)).date()
        opening = datetime.combine(future_day, datetime.min.time(), tzinfo=timezone.utc)
        self.args["sessions"] = [self.sessions[0], Session(
            future_day, opening, opening + timedelta(hours=20), opening + timedelta(hours=17))]
        seen = []
        with self.assertRaisesRegex(ValueError, "chronology"):
            run_mkd_backtest(None, signal=lambda *args: seen.append(args), **self.args)
        load.assert_not_called()
        self.assertEqual(seen, [])

    @patch("quantedge.mkd_backtest.load_history")
    def test_cutoff_before_close_rejected_before_history_read(self, load):
        s = self.sessions[0]
        self.args["sessions"] = [Session(s.day, s.opens_at, s.closes_at, s.cutoff)]
        with self.assertRaisesRegex(ValueError, "chronology"):
            run_mkd_backtest(None, signal=lambda *_: True, **self.args)
        load.assert_not_called()

    @patch("quantedge.mkd_backtest.load_history")
    def test_omitted_visible_session_aborts_before_signal(self, load):
        self.args["sessions"] = [session(16), session(18)]
        first = Bar(date(2026, 11, 16), 10, 11)
        omitted = Bar(date(2026, 11, 17), 12, 13)
        last = Bar(date(2026, 11, 18), 14, 15)
        load.side_effect = [(first,), (first, omitted, last)]
        seen = []
        with self.assertRaisesRegex(ValueError, "skips a visible session"):
            run_mkd_backtest(None, signal=lambda history, day: seen.append(day) or True, **self.args)
        self.assertEqual(seen, [first.day])

    @patch("quantedge.mkd_backtest.load_history")
    @patch("quantedge.calendar.exchange_sessions")
    def test_calendar_rejects_missing_session_before_history_read(self, calendar, load):
        self.args["sessions"] = [session(16), session(18)]
        calendar.return_value = [session(16), session(17), session(18)]
        with self.assertRaisesRegex(ValueError, "does not match exchange calendar"):
            run_mkd_backtest(None, signal=lambda *_: True, calendar_name="XNYS", **self.args)
        load.assert_not_called()

    @patch("quantedge.mkd_backtest.load_history")
    @patch("quantedge.calendar.exchange_sessions")
    def test_calendar_rejects_wrong_close_before_history_read(self, calendar, load):
        wrong = self.sessions[1]
        calendar.return_value = [self.sessions[0], Session(wrong.day, wrong.opens_at,
            wrong.cutoff, wrong.closes_at.replace(hour=16))]
        with self.assertRaisesRegex(ValueError, "does not match exchange calendar"):
            run_mkd_backtest(None, signal=lambda *_: True, calendar_name="XNYS", **self.args)
        load.assert_not_called()

    @patch("quantedge.mkd_backtest.load_history")
    @patch("quantedge.calendar.exchange_sessions")
    def test_calendar_accepts_complete_manifest_with_custom_cutoffs(self, calendar, load):
        calendar.return_value = self.sessions
        first, second = (Bar(s.day, 10, 11) for s in self.sessions)
        load.side_effect = [(first,), (first, second)]
        result = run_mkd_backtest(None, signal=lambda *_: True, calendar_name="XNYS", **self.args)
        calendar.assert_called_once_with("XNYS", self.args["history_start"], second.day)
        self.assertEqual(result.trades[0].day, second.day)

    @patch("quantedge.mkd_backtest.load_history")
    def test_calendar_gap_without_visible_session_is_allowed(self, load):
        self.args["sessions"] = [session(16), session(18)]
        first = Bar(date(2026, 11, 16), 10, 11)
        last = Bar(date(2026, 11, 18), 14, 15)
        load.side_effect = [(first,), (first, last)]
        result = run_mkd_backtest(None, signal=lambda *_: True, **self.args)
        self.assertEqual(result.trades[0].day, last.day)

class InMemoryHistoryCursor:
    """Minimal read-only history fixture that applies the query's PIT bounds."""
    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execute(self, sql, params):
        _, _, start, end, published_cutoff, available_cutoff = params
        visible = {}
        for revision, row in self.rows:
            day, _, _, _, _, published, available = row
            if start <= day <= end and published <= published_cutoff and available <= available_cutoff:
                if day not in visible or revision > visible[day][0]:
                    visible[day] = (revision, row)
        self.result = [visible[day][1] for day in sorted(visible)]

    def fetchall(self):
        return self.result


class InMemoryHistoryConnection:
    def __init__(self, rows):
        self.rows = rows

    def cursor(self):
        return InMemoryHistoryCursor(self.rows)


class PointInTimeIntegrationTests(unittest.TestCase):
    def test_signal_close_sizing_uses_original_snapshot_not_later_revision(self):
        first, second = session(16), session(17)
        def row(s, opening, closing, published):
            return (s.day, opening, closing, 'EUR', 'valid', published, published)
        rows = [(1, row(first, 10, 10, first.closes_at)),
                (2, row(first, 10, 50, second.closes_at)),
                (1, row(second, 8, 9, second.closes_at))]
        result = run_mkd_backtest(
            InMemoryHistoryConnection(rows),
            instrument_id='00000000-0000-0000-0000-000000000001',
            provider='fixture', currency='EUR', history_start=first.day,
            sessions=[first, second], initial_cash=100, sizing='signal_close',
            signal=lambda *_: True)
        self.assertEqual((result.trades[0].quantity, result.trades[0].price), (10, 8))

    def test_revisions_only_affect_later_signal_and_never_reprice_past_trade(self):
        sessions = [session(16), session(17), session(18)]
        def row(day, opening, closing, published, quality='valid'):
            return (day, opening, closing, 'EUR', quality, published, published)
        rows = [
            (1, row(sessions[0].day, 10, 11, sessions[0].closes_at)),
            (2, row(sessions[0].day, 10, 99, sessions[1].closes_at)),
            (1, row(sessions[1].day, 20, 21, sessions[1].closes_at)),
            (2, row(sessions[1].day, 50, 51, sessions[2].closes_at)),
            (1, row(sessions[2].day, 30, 31, sessions[2].closes_at)),
        ]
        observed = []
        result = run_mkd_backtest(
            InMemoryHistoryConnection(rows),
            instrument_id='00000000-0000-0000-0000-000000000001',
            provider='fixture', currency='EUR', history_start=sessions[0].day,
            sessions=sessions, initial_cash=100, sizing="execution_open",
            signal=lambda history, day: observed.append(tuple(b.close for b in history)) or True)
        self.assertEqual(observed, [(11,), (99, 21), (99, 51, 31)])
        self.assertEqual((result.trades[0].day, result.trades[0].price), (sessions[1].day, 20))

    def test_unverified_revision_cannot_feed_signal(self):
        s = session(16)
        row = (s.day, 10, 11, 'EUR', 'staged_unverified', s.closes_at, s.closes_at)
        observed = []
        with self.assertRaisesRegex(ValueError, 'unqualified'):
            run_mkd_backtest(
                InMemoryHistoryConnection([(1, row)]),
                instrument_id='00000000-0000-0000-0000-000000000001',
                provider='fixture', currency='EUR', history_start=s.day,
                sessions=[s], signal=lambda *args: observed.append(args) or True)
        self.assertEqual(observed, [])

    @patch("quantedge.calendar.exchange_sessions")
    def test_verified_calendar_rejects_preclose_warmup_and_non_session_bars(self, calendar):
        warmup, current = session(16), session(17)
        calendar.return_value = [warmup, current]
        current_row = (current.day, 20, 21, 'EUR', 'valid', current.closes_at, current.closes_at)
        early = warmup.opens_at
        bad_rows = [
            (warmup.day, 10, 11, 'EUR', 'valid', early, early),
            (date(2026, 11, 15), 10, 11, 'EUR', 'valid', warmup.closes_at, warmup.closes_at),
        ]
        for bad in bad_rows:
            with self.subTest(day=bad[0]):
                observed = []
                with self.assertRaisesRegex(ValueError, 'unqualified'):
                    run_mkd_backtest(
                        InMemoryHistoryConnection([(1, bad), (1, current_row)]),
                        instrument_id='00000000-0000-0000-0000-000000000001',
                        provider='fixture', currency='EUR', history_start=bad[0],
                        sessions=[current], calendar_name='XNYS',
                        signal=lambda *args: observed.append(args) or True)
                self.assertEqual(observed, [])

    @patch("quantedge.calendar.exchange_sessions")
    def test_verified_calendar_rejects_missing_warmup_before_signal(self, calendar):
        first, missing, current = session(16), session(17), session(18)
        calendar.return_value = [first, missing, current]
        rows = [(1, (s.day, 10, 11, 'EUR', 'valid', s.closes_at, s.closes_at))
                for s in (first, current)]
        seen = []
        with self.assertRaisesRegex(ValueError, 'incomplete qualified calendar history'):
            run_mkd_backtest(
                InMemoryHistoryConnection(rows),
                instrument_id='00000000-0000-0000-0000-000000000001',
                provider='fixture', currency='EUR', history_start=first.day,
                sessions=[current], calendar_name='XNYS',
                signal=lambda history, day: seen.append(history) or True)
        self.assertEqual(seen, [])

    @patch("quantedge.calendar.exchange_sessions")
    def test_verified_calendar_accepts_qualified_warmup(self, calendar):
        warmup, current = session(16), session(17)
        calendar.return_value = [warmup, current]
        rows = [(1, (s.day, 10, 11, 'EUR', 'valid', s.closes_at, s.closes_at))
                for s in (warmup, current)]
        seen = []
        run_mkd_backtest(
            InMemoryHistoryConnection(rows),
            instrument_id='00000000-0000-0000-0000-000000000001',
            provider='fixture', currency='EUR', history_start=warmup.day,
            sessions=[current], calendar_name='XNYS',
            signal=lambda history, day: seen.append(history) or None)
        self.assertEqual(len(seen[0]), 2)
