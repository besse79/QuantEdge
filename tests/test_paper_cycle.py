import unittest
from datetime import date, datetime, timedelta, timezone
from quantedge.mkd_backtest import Session
from unittest.mock import MagicMock, call, patch
from uuid import uuid4
from quantedge.paper_cycle import run_cycle

class CycleTests(unittest.TestCase):
    def setUp(self):
        self.mark_patch = patch("quantedge.paper_cycle.record_mark",
                                return_value={"status": "recorded"})
        self.mark_patch.start()
        self.addCleanup(self.mark_patch.stop)

    def test_missing_or_mismatched_history_calendar_fails_before_database(self):
        key = str(uuid4())
        row = dict(instrument_id=key, provider="test", currency="EUR", momentum=1,
                   close=10, research_candidate=True, signal_session="2026-11-26",
                   signal_close="2026-11-26T16:30:00+00:00", signal_at="2026-11-26T18:00:00+00:00")
        session = dict(calendar="XPAR", execution_session="2026-11-27",
                       session_close="2026-11-27T16:30:00+00:00", signal_at=row["signal_at"])
        for history_calendar in (None, "XNYS"):
            mkd, paper = MagicMock(), MagicMock()
            report = dict(source="MKD_QUALIFIED_HISTORY", ranked=[dict(row, history_calendar=history_calendar)], rejected=[])
            with self.subTest(history_calendar=history_calendar), self.assertRaisesRegex(ValueError, "calendar"):
                run_cycle(mkd, paper, report, [key], {key: session},
                          as_of=datetime(2026, 11, 27, 20, tzinfo=timezone.utc),
                          fx_provider="test", universe_verified=True, authorized=True)
            mkd.cursor.assert_not_called()
            paper.transaction.assert_not_called()

    def test_disabled_cycle_has_no_database_effect(self):
        mkd,paper=MagicMock(),MagicMock()
        with self.assertRaises(ValueError):
            run_cycle(mkd,paper,{},[],{},as_of=None,fx_provider="test")
        paper.transaction.assert_not_called()
        mkd.cursor.assert_not_called()

    def test_unverified_research_report_has_no_database_effect(self):
        mkd, paper = MagicMock(), MagicMock()
        key = str(uuid4())
        report = {"source": "MKD_MIXED_RESEARCH", "rejected": [],
                  "ranked": [dict(instrument_id=key, currency="EUR", momentum=1, close=10)]}
        with self.assertRaisesRegex(ValueError, "qualified history"):
            run_cycle(mkd, paper, report, [key], {}, as_of=None, fx_provider="test",
                      authorized=True, universe_verified=True)
        paper.transaction.assert_not_called()
        mkd.cursor.assert_not_called()

    def test_scan_chronology_must_match_before_any_database_effect(self):
        key = str(uuid4())
        row = dict(instrument_id=key, provider="test", currency="EUR", momentum=1,
                   close=10, research_candidate=True, history_calendar="XPAR", signal_close="2026-11-26T17:00:00+00:00", signal_session="2026-11-26",
                   signal_at="2026-11-26T18:00:00+00:00")
        report = dict(source="MKD_QUALIFIED_HISTORY", ranked=[row], rejected=[])
        session = dict(execution_session="2026-11-27",
                       signal_at="2026-11-26T18:00:00+00:00")
        for changes in ({"signal_at": "2026-11-26T19:00:00+00:00"},
                        {"signal_at": "2026-11-26T18:00:00"},
                        {"execution_session": "2026-11-26"}):
            mkd, paper = MagicMock(), MagicMock()
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "chronology"):
                run_cycle(mkd, paper, report, [key], {key: dict(session, **changes)},
                          as_of=None, fx_provider="test", authorized=True, universe_verified=True)
            paper.transaction.assert_not_called()
            mkd.cursor.assert_not_called()
        for close in ("2026-11-26T19:00:00+00:00", "2026-11-26T17:00:00", "2026-11-25T17:00:00+00:00"):
            paper = MagicMock()
            with self.subTest(close=close), self.assertRaisesRegex(ValueError, "chronology"):
                run_cycle(MagicMock(), paper, dict(report, ranked=[dict(row, history_calendar="XPAR", signal_close=close)]),
                          [key], {key: session}, as_of=None, fx_provider="test",
                          authorized=True, universe_verified=True)
            paper.transaction.assert_not_called()
        missing = dict(row)
        del missing["signal_at"]
        paper = MagicMock()
        with self.assertRaisesRegex(ValueError, "chronology"):
            run_cycle(MagicMock(), paper, dict(report, ranked=[missing]), [key],
                      {key: session}, as_of=None, fx_provider="test",
                      authorized=True, universe_verified=True)
        paper.transaction.assert_not_called()

    def test_matching_scan_chronology_reaches_simulation(self):
        key = str(uuid4())
        row = dict(instrument_id=key, provider="test", currency="EUR", momentum=1,
                   close=10, research_candidate=True, history_calendar="XPAR", signal_close="2026-11-26T16:30:00+00:00", signal_session="2026-11-26",
                   signal_at="2026-11-26T18:00:00+00:00")
        report = dict(source="MKD_QUALIFIED_HISTORY", ranked=[row], rejected=[])
        session = dict(execution_session="2026-11-27", calendar="XPAR",
                       session_close="2026-11-27T16:30:00+00:00",
                       signal_at="2026-11-26T19:00:00+01:00")
        paper = MagicMock()
        cursor = paper.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [("quantedge_paper",), (500,), ("2026-11-27",), None, None]
        with patch("quantedge.paper_cycle.snapshot", return_value={"cash": "500", "positions": []}), \
             patch("quantedge.paper_cycle.exchange_sessions", return_value=self.calendar()), \
             patch("quantedge.paper_cycle.load_fill", return_value={"price": 10}) as load_fill, \
             patch("quantedge.paper_cycle.rebalance", return_value=[]), \
             patch("quantedge.paper_cycle.execute_batch", return_value=[]) as execute:
            result = run_cycle(None, paper, report, [key], {key: session},
                               as_of=datetime(2026, 11, 27, 20, tzinfo=timezone.utc), fx_provider="test", authorized=True,
                               universe_verified=True)
        self.assertEqual(result["status"], "recorded")
        execute.assert_called_once()
        self.assertEqual(load_fill.call_args.kwargs["expected_currency"], "EUR")

    def test_order_quantities_use_signal_prices_and_fx_before_fills(self):
        key = str(uuid4())
        row = dict(instrument_id=key, provider="test", currency="USD", momentum=1,
                   close=10, research_candidate=True, history_calendar="XPAR",
                   signal_session="2026-11-26", signal_close="2026-11-26T16:30:00+00:00",
                   signal_at="2026-11-26T18:00:00+00:00")
        session = dict(calendar="XPAR", execution_session="2026-11-27",
                       session_close="2026-11-27T16:30:00+00:00", signal_at=row["signal_at"])
        paper = MagicMock()
        paper.cursor.return_value.__enter__.return_value.fetchone.side_effect = [
            ("quantedge_paper",), (500,), (date(2026, 11, 27),), None, None]
        events = []
        def sizing(account, ranked, prices, **kwargs):
            events.append(("size", prices[key]))
            return []
        def fill(*args, **kwargs):
            events.append(("fill", 100))
            return {"price": 100}
        from decimal import Decimal
        with patch("quantedge.paper_cycle.exchange_sessions", return_value=self.calendar()), \
             patch("quantedge.paper_cycle.snapshot", return_value={"cash": "500", "positions": []}), \
             patch("quantedge.paper_cycle.eur_rate", return_value=Decimal("0.9")) as fx, \
             patch("quantedge.paper_cycle.rebalance", side_effect=sizing), \
             patch("quantedge.paper_cycle.load_fill", side_effect=fill), \
             patch("quantedge.paper_cycle.execute_batch", return_value=[]):
            run_cycle(None, paper, dict(source="MKD_QUALIFIED_HISTORY", ranked=[row], rejected=[]),
                      [key], {key: session}, as_of=datetime(2026, 11, 27, 20, tzinfo=timezone.utc),
                      fx_provider="test", authorized=True, universe_verified=True)
        self.assertEqual(events, [("size", Decimal("9.0")), ("fill", 100)])
        self.assertEqual(fx.call_args.kwargs["as_of"], datetime.fromisoformat(row["signal_at"]))
        self.assertEqual(fx.call_args.kwargs["day"], date(2026, 11, 26))

    def test_unaffordable_fixed_orders_abort_cycle(self):
        key = str(uuid4())
        row = dict(instrument_id=key, provider="test", currency="EUR", momentum=1,
                   close=10, research_candidate=True, history_calendar="XPAR",
                   signal_session="2026-11-26", signal_close="2026-11-26T16:30:00+00:00",
                   signal_at="2026-11-26T18:00:00+00:00")
        session = dict(calendar="XPAR", execution_session="2026-11-27",
                       session_close="2026-11-27T16:30:00+00:00", signal_at=row["signal_at"])
        paper = MagicMock()
        paper.cursor.return_value.__enter__.return_value.fetchone.side_effect = [
            ("quantedge_paper",), (500,), (date(2026, 11, 27),), None, None]
        with patch("quantedge.paper_cycle.exchange_sessions", return_value=self.calendar()), \
             patch("quantedge.paper_cycle.snapshot", return_value={"cash": "500", "positions": []}), \
             patch("quantedge.paper_cycle.load_fill", return_value={"price": "100"}), \
             patch("quantedge.paper_cycle.execute_batch", side_effect=ValueError("insufficient cash")) as execute:
            with self.assertRaisesRegex(ValueError, "insufficient cash"):
                run_cycle(None, paper, dict(source="MKD_QUALIFIED_HISTORY", ranked=[row], rejected=[]),
                          [key], {key: session}, as_of=datetime(2026, 11, 27, 20, tzinfo=timezone.utc),
                          fx_provider="test", authorized=True, universe_verified=True)
        self.assertEqual(execute.call_args.args[1][0]["quantity"], 10)
        self.assertIsNotNone(paper.transaction.return_value.__exit__.call_args.args[0])

    def test_cutoff_before_any_execution_close_fails_before_transaction(self):
        keys = [str(uuid4()), str(uuid4())]
        row = dict(provider="test", currency="EUR", momentum=1, close=10,
                   research_candidate=True, history_calendar="XPAR",
                   signal_session="2026-11-26", signal_close="2026-11-26T16:30:00+00:00",
                   signal_at="2026-11-26T18:00:00+00:00")
        report = dict(source="MKD_QUALIFIED_HISTORY",
                      ranked=[dict(row, instrument_id=key) for key in keys], rejected=[])
        sessions = {key: dict(calendar="XPAR", execution_session="2026-11-27",
                             session_close="2026-11-27T16:30:00+00:00",
                             signal_at=row["signal_at"]) for key in keys}
        mkd, paper = MagicMock(), MagicMock()
        with patch("quantedge.paper_cycle.exchange_sessions", return_value=self.calendar()):
            with self.assertRaisesRegex(ValueError, "calendar"):
                run_cycle(mkd, paper, report, keys, sessions,
                          as_of=datetime(2026, 11, 27, 16, 29, tzinfo=timezone.utc),
                          fx_provider="test", authorized=True, universe_verified=True)
        paper.transaction.assert_not_called()
        mkd.cursor.assert_not_called()

    def test_cutoff_at_execution_close_passes_preflight(self):
        key = str(uuid4())
        row = dict(instrument_id=key, provider="test", currency="EUR", momentum=1,
                   close=10, research_candidate=True, history_calendar="XPAR",
                   signal_session="2026-11-26", signal_close="2026-11-26T16:30:00+00:00",
                   signal_at="2026-11-26T18:00:00+00:00")
        session = dict(calendar="XPAR", execution_session="2026-11-27",
                       session_close="2026-11-27T16:30:00+00:00", signal_at=row["signal_at"])
        paper = MagicMock()
        paper.cursor.return_value.__enter__.return_value.fetchone.side_effect = [("quantedge_paper",), (500,), None, ("fingerprint",)]
        with patch("quantedge.paper_cycle._cycle_fingerprint", return_value="fingerprint"), \
             patch("quantedge.paper_cycle.exchange_sessions", return_value=self.calendar()):
            result = run_cycle(MagicMock(), paper,
                               dict(source="MKD_QUALIFIED_HISTORY", ranked=[row], rejected=[]),
                               [key], {key: session},
                               as_of=datetime(2026, 11, 27, 16, 30, tzinfo=timezone.utc),
                               fx_provider="test", authorized=True, universe_verified=True)
        self.assertEqual(result["status"], "duplicate")

    def test_backdated_cycle_is_rejected_before_reading_market_data(self):
        key = str(uuid4())
        row = dict(instrument_id=key, provider="test", currency="EUR", momentum=1,
                   close=10, research_candidate=True, signal_session="2026-11-26",
                   history_calendar="XPAR", signal_close="2026-11-26T16:30:00+00:00", signal_at="2026-11-26T18:00:00+00:00")
        report = dict(source="MKD_QUALIFIED_HISTORY", ranked=[row], rejected=[])
        session = dict(execution_session="2026-11-27", calendar="XPAR",
                       session_close="2026-11-27T16:30:00+00:00", signal_at=row["signal_at"])
        paper, mkd = MagicMock(), MagicMock()
        cursor = paper.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [("quantedge_paper",), (500,), (date(2026, 11, 27),), (1,)]
        with patch("quantedge.paper_cycle.exchange_sessions", return_value=self.calendar()), \
             patch("quantedge.paper_cycle.snapshot") as snapshot:
            with self.assertRaisesRegex(ValueError, "chronological order"):
                run_cycle(mkd, paper, report, [key], {key: session},
                          as_of=datetime(2026, 11, 27, 20, tzinfo=timezone.utc),
                          fx_provider="test", authorized=True, universe_verified=True)
        snapshot.assert_not_called()
        mkd.cursor.assert_not_called()
        self.assertIsNotNone(paper.transaction.return_value.__exit__.call_args.args[0])

    def test_later_direct_trade_blocks_even_no_order_cycle(self):
        key = str(uuid4())
        row = dict(instrument_id=key, provider="test", currency="EUR", momentum=1,
                   close=10, research_candidate=True, signal_session="2026-11-26",
                   history_calendar="XPAR", signal_close="2026-11-26T16:30:00+00:00",
                   signal_at="2026-11-26T18:00:00+00:00")
        session = dict(execution_session="2026-11-27", calendar="XPAR",
                       session_close="2026-11-27T16:30:00+00:00", signal_at=row["signal_at"])
        paper, mkd = MagicMock(), MagicMock()
        paper.cursor.return_value.__enter__.return_value.fetchone.side_effect = [
            ("quantedge_paper",), (500,), (date(2026, 11, 27),), None, (1,)]
        with patch("quantedge.paper_cycle.exchange_sessions", return_value=self.calendar()), \
             patch("quantedge.paper_cycle.snapshot") as snapshot:
            with self.assertRaisesRegex(ValueError, "chronological order"):
                run_cycle(mkd, paper, dict(source="MKD_QUALIFIED_HISTORY", ranked=[row], rejected=[]),
                          [key], {key: session}, as_of=datetime(2026, 11, 27, 20, tzinfo=timezone.utc),
                          fx_provider="test", authorized=True, universe_verified=True)
        snapshot.assert_not_called()
        mkd.cursor.assert_not_called()
        self.assertIsNotNone(paper.transaction.return_value.__exit__.call_args.args[0])
        query, parameters = paper.cursor.return_value.__enter__.return_value.execute.call_args.args
        self.assertIn("executed_at >= %s", query)
        self.assertEqual(parameters, (datetime.fromisoformat(row["signal_at"]),))

    def test_signal_cutoff_excludes_later_and_simultaneous_account_trades(self):
        key = str(uuid4())
        signal_at = datetime(2026, 11, 26, 18, tzinfo=timezone.utc)
        row = dict(instrument_id=key, provider="test", currency="EUR", momentum=1,
                   close=10, research_candidate=True, signal_session="2026-11-26",
                   history_calendar="XPAR", signal_close="2026-11-26T16:30:00+00:00",
                   signal_at=signal_at.isoformat())
        session = dict(execution_session="2026-11-27", calendar="XPAR",
                       session_close="2026-11-27T16:30:00+00:00", signal_at=row["signal_at"])
        for offset in (-1, 0, 1):
            with self.subTest(seconds_after_signal=offset):
                paper = MagicMock()
                cursor = paper.cursor.return_value.__enter__.return_value
                trade_time = signal_at + timedelta(seconds=offset)
                responses = iter([("quantedge_paper",), (500,), (date(2026, 11, 27),), None])
                def fetchone():
                    args = cursor.execute.call_args.args
                    query = args[0]
                    if "FROM qe_paper_trade" in query:
                        params = args[1]
                        self.assertIn("executed_at >= %s", query)
                        return (1,) if trade_time >= params[0] else None
                    return next(responses)
                cursor.fetchone.side_effect = fetchone
                with patch("quantedge.paper_cycle.exchange_sessions", return_value=self.calendar()), \
                     patch("quantedge.paper_cycle.snapshot", return_value={"cash": "500", "positions": []}) as snapshot, \
                     patch("quantedge.paper_cycle.load_fill", return_value={}), \
                     patch("quantedge.paper_cycle.rebalance", return_value=[]), \
                     patch("quantedge.paper_cycle.execute_batch", return_value=[]):
                    kwargs = dict(as_of=datetime(2026, 11, 27, 20, tzinfo=timezone.utc),
                                  fx_provider="test", universe_verified=True, authorized=True)
                    report = dict(source="MKD_QUALIFIED_HISTORY", ranked=[row], rejected=[])
                    if offset >= 0:
                        with self.assertRaisesRegex(ValueError, "chronological order"):
                            run_cycle(None, paper, report, [key], {key: session}, **kwargs)
                        snapshot.assert_not_called()
                    else:
                        result = run_cycle(None, paper, report, [key], {key: session}, **kwargs)
                        self.assertEqual(result["status"], "recorded")
                        snapshot.assert_has_calls([call(paper), call(paper)])

    def test_duplicate_cycle_remains_idempotent(self):
        key = str(uuid4())
        row = dict(instrument_id=key, provider="test", currency="EUR", momentum=1,
                   close=10, research_candidate=True, signal_session="2026-11-26",
                   history_calendar="XPAR", signal_close="2026-11-26T16:30:00+00:00", signal_at="2026-11-26T18:00:00+00:00")
        session = dict(execution_session="2026-11-27", calendar="XPAR",
                       session_close="2026-11-27T16:30:00+00:00", signal_at=row["signal_at"])
        paper, mkd = MagicMock(), MagicMock()
        paper.cursor.return_value.__enter__.return_value.fetchone.side_effect = [
            ("quantedge_paper",), (500,), None, ("fingerprint",)]
        with patch("quantedge.paper_cycle._cycle_fingerprint", return_value="fingerprint"), \
             patch("quantedge.paper_cycle.exchange_sessions", return_value=self.calendar()), \
             patch("quantedge.paper_cycle.snapshot") as snapshot:
            result = run_cycle(mkd, paper, dict(source="MKD_QUALIFIED_HISTORY", ranked=[row], rejected=[]),
                               [key], {key: session}, as_of=datetime(2026, 11, 27, 20, tzinfo=timezone.utc),
                               fx_provider="test", authorized=True, universe_verified=True)
        self.assertEqual(result, {"status": "duplicate", "orders": []})
        snapshot.assert_not_called()
        mkd.cursor.assert_not_called()

    def test_conflicting_and_legacy_replays_fail_closed(self):
        key = str(uuid4())
        row = dict(instrument_id=key, provider="test", currency="EUR", momentum=1,
                   close=10, research_candidate=True, signal_session="2026-11-26",
                   history_calendar="XPAR", signal_close="2026-11-26T16:30:00+00:00",
                   signal_at="2026-11-26T18:00:00+00:00")
        report = dict(source="MKD_QUALIFIED_HISTORY", ranked=[row], rejected=[])
        session = dict(execution_session="2026-11-27", calendar="XPAR",
                       session_close="2026-11-27T16:30:00+00:00", signal_at=row["signal_at"])
        for existing in (("different",), (None,), None):
            paper, mkd = MagicMock(), MagicMock()
            paper.cursor.return_value.__enter__.return_value.fetchone.side_effect = [
                ("quantedge_paper",), (500,), None, existing]
            with self.subTest(existing=existing), \
                 patch("quantedge.paper_cycle.exchange_sessions", return_value=self.calendar()), \
                 self.assertRaisesRegex(ValueError, "conflicting or unverifiable"):
                run_cycle(mkd, paper, report, [key], {key: session},
                          as_of=datetime(2026, 11, 27, 20, tzinfo=timezone.utc),
                          fx_provider="test", authorized=True, universe_verified=True)
            mkd.cursor.assert_not_called()
            self.assertIsNotNone(paper.transaction.return_value.__exit__.call_args.args[0])

    def test_fingerprint_binds_simulation_inputs(self):
        from quantedge.paper_cycle import _cycle_fingerprint
        cutoff = datetime(2026, 11, 27, 20, tzinfo=timezone.utc)
        args = ({"ranked": [{"close": 10}]}, ["id"], {"id": {"calendar": "XPAR"}}, cutoff, "free", 0)
        baseline = _cycle_fingerprint(*args)
        self.assertEqual(baseline, _cycle_fingerprint(*args))
        for index, value in ((0, {"ranked": [{"close": 11}]}),
                             (1, ["other"]), (2, {"id": {"calendar": "XNYS"}}),
                             (3, cutoff + timedelta(seconds=1)), (4, "other"), (5, 1)):
            changed = list(args)
            changed[index] = value
            self.assertNotEqual(baseline, _cycle_fingerprint(*changed))

    @staticmethod
    def calendar():
        def session(day):
            opening = datetime.fromisoformat(day + "T08:00:00+00:00")
            close = datetime.fromisoformat(day + "T16:30:00+00:00")
            return Session(date.fromisoformat(day), opening, close + timedelta(hours=2), close)
        return [session("2026-11-26"), session("2026-11-27")]

    def test_calendar_preflight_rejects_skipped_session_and_wrong_closes(self):
        key = str(uuid4())
        row = dict(instrument_id=key, provider="test", currency="EUR", momentum=1,
                   close=10, research_candidate=True, signal_session="2026-11-26",
                   history_calendar="XPAR", signal_close="2026-11-26T16:30:00+00:00", signal_at="2026-11-26T18:00:00+00:00")
        report = dict(source="MKD_QUALIFIED_HISTORY", ranked=[row], rejected=[])
        session = dict(calendar="XPAR", execution_session="2026-11-27",
                       session_close="2026-11-27T16:30:00+00:00", signal_at=row["signal_at"])
        for changes, calendar in (({}, [self.calendar()[0], self.calendar()[0], self.calendar()[1]]),
                                  ({"session_close": "2026-11-27T15:30:00+00:00"}, self.calendar()),
                                  ({"calendar": None}, [])):
            mkd, paper = MagicMock(), MagicMock()
            with self.subTest(changes=changes), patch("quantedge.paper_cycle.exchange_sessions", return_value=calendar):
                with self.assertRaisesRegex(ValueError, "calendar"):
                    run_cycle(mkd, paper, report, [key], {key: dict(session, **changes)},
                              as_of=datetime(2026, 11, 27, 20, tzinfo=timezone.utc),
                              fx_provider="test", authorized=True, universe_verified=True)
            mkd.cursor.assert_not_called()
            paper.transaction.assert_not_called()

    def test_signal_must_be_available_before_next_session_opens(self):
        key = str(uuid4())
        row = dict(instrument_id=key, provider="test", currency="EUR", momentum=1,
                   close=10, research_candidate=True, signal_session="2026-11-26",
                   history_calendar="XPAR", signal_close="2026-11-26T16:30:00+00:00")
        for signal_at in ("2026-11-27T08:00:00+00:00", "2026-11-27T09:00:00+00:00"):
            report = dict(source="MKD_QUALIFIED_HISTORY", ranked=[dict(row, signal_at=signal_at)], rejected=[])
            session = dict(calendar="XPAR", execution_session="2026-11-27",
                           session_close="2026-11-27T16:30:00+00:00", signal_at=signal_at)
            mkd, paper = MagicMock(), MagicMock()
            with self.subTest(signal_at=signal_at), patch("quantedge.paper_cycle.exchange_sessions", return_value=self.calendar()):
                with self.assertRaisesRegex(ValueError, "calendar"):
                    run_cycle(mkd, paper, report, [key], {key: session},
                              as_of=datetime(2026, 11, 27, 20, tzinfo=timezone.utc),
                              fx_provider="test", authorized=True, universe_verified=True)
            mkd.cursor.assert_not_called()
            paper.transaction.assert_not_called()

    def test_future_cutoff_rejected_before_any_database_access(self):
        key = str(uuid4())
        row = dict(instrument_id=key, provider="test", currency="EUR", momentum=1,
                   close=10, research_candidate=True, history_calendar="XPAR", signal_close="2026-11-26T17:00:00+00:00",
                   signal_session="2026-11-26", signal_at="2026-11-26T18:00:00+00:00")
        report = dict(source="MKD_QUALIFIED_HISTORY", ranked=[row], rejected=[])
        session = dict(execution_session="2026-11-27", signal_at=row["signal_at"])
        for cutoff in (None, datetime.now(), datetime.now(timezone.utc) + timedelta(days=1)):
            mkd, paper = MagicMock(), MagicMock()
            with self.subTest(cutoff=cutoff), self.assertRaisesRegex(ValueError, "cutoff"):
                run_cycle(mkd, paper, report, [key], {key: session}, as_of=cutoff,
                          fx_provider="test", authorized=True, universe_verified=True)
            mkd.cursor.assert_not_called()
            paper.transaction.assert_not_called()

    def test_mixed_signal_snapshots_abort_before_database_access(self):
        first, second = str(uuid4()), str(uuid4())
        row = dict(provider="test", currency="EUR", momentum=1, close=10,
                   research_candidate=True, signal_session="2026-11-26",
                   history_calendar="XPAR", signal_close="2026-11-26T17:00:00+00:00",
                   signal_at="2026-11-26T18:00:00+00:00")
        for changes in (dict(signal_at="2026-11-26T19:00:00+00:00"),
                        dict(signal_session="2026-11-25", history_calendar="XPAR", signal_close="2026-11-25T17:00:00+00:00")):
            rows = [dict(row, instrument_id=first), dict(row, instrument_id=second, **changes)]
            sessions = {r["instrument_id"]: dict(execution_session="2026-11-27",
                        signal_at=r["signal_at"]) for r in rows}
            mkd, paper = MagicMock(), MagicMock()
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "mixed signal snapshots"):
                run_cycle(mkd, paper, dict(source="MKD_QUALIFIED_HISTORY", ranked=rows, rejected=[]),
                          [first, second], sessions, as_of=None, fx_provider="test",
                          authorized=True, universe_verified=True)
            mkd.cursor.assert_not_called()
            paper.transaction.assert_not_called()
