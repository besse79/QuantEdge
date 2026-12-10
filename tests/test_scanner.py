import unittest
from datetime import date, timedelta, datetime, timezone
from unittest.mock import MagicMock, patch
from quantedge.backtest import Bar
from quantedge.scanner import Candidate, scan, scan_observed

class ScannerTests(unittest.TestCase):
    @patch("quantedge.scanner.factor_snapshot", return_value={
        "momentum_12_1": 0.1, "trend_50_200": 0.02,
        "close_above_sma200": True, "annualized_volatility_63d": 0.15,
        "max_drawdown_252d": -0.1,
    })
    @patch("quantedge.mkd_observations.research_history")
    @patch("quantedge.calendar.exchange_sessions")
    def test_observed_scan_ranks_complete_unverified_data_with_trace_only(self, calendar, history, factors):
        from quantedge.mkd_backtest import Session
        days = [date(2025, 1, 2), date(2025, 1, 3)]
        sessions = [Session(day,
            datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc),
            datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)+timedelta(hours=19),
            datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)+timedelta(hours=17))
            for day in days]
        calendar.return_value = sessions
        candidate = Candidate("00000000-0000-0000-0000-000000000001", "yahoo", "EUR")
        history.return_value = {
            "instrument_id": candidate.instrument_id, "source": "MKD_MIXED_RESEARCH",
            "point_in_time_verified": False, "backtest_eligible": False,
            "paper_eligible": False, "items": [
                {"date": days[0].isoformat(), "close": 10.0,
                 "quality_status": "legacy_unverified"},
                {"date": days[1].isoformat(), "close": 11.0,
                 "quality_status": "staged_unverified"},
            ]}
        as_of = datetime(2025, 1, 4, 12, tzinfo=timezone.utc)
        report = scan_observed([candidate], start=days[0], end=days[1],
                               as_of=as_of, calendar_name="XPAR")
        self.assertEqual(report["source"], "MKD_MIXED_RESEARCH")
        self.assertFalse(report["certified"])
        self.assertFalse(report["backtest_eligible"])
        self.assertFalse(report["paper_eligible"])
        row = report["ranked"][0]
        self.assertEqual(row["quality_status_counts"], {
            "legacy_unverified": 1, "staged_unverified": 1})
        self.assertFalse(row["certified"])
        self.assertFalse(row["paper_eligible"])
        self.assertIn("RESEARCH ONLY", row["research_warning"])
        self.assertEqual(len(row["signal_provenance"]["bars_sha256"]), 64)
        self.assertEqual(len(row["signal_provenance"]["sha256"]), 64)
        factors.assert_called_once()

    @patch("quantedge.scanner.factor_snapshot")
    @patch("quantedge.mkd_observations.research_history")
    @patch("quantedge.calendar.exchange_sessions")
    def test_observed_scan_rejects_missing_calendar_sessions(self, calendar, history, factors):
        from quantedge.mkd_backtest import Session
        days = [date(2025, 1, 2), date(2025, 1, 3)]
        calendar.return_value = [Session(day,
            datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc),
            datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)+timedelta(hours=19),
            datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)+timedelta(hours=17))
            for day in days]
        candidate = Candidate("00000000-0000-0000-0000-000000000001", "yahoo", "EUR")
        history.return_value = {"instrument_id": candidate.instrument_id,
            "source": "MKD_MIXED_RESEARCH", "point_in_time_verified": False,
            "backtest_eligible": False, "paper_eligible": False, "items": [
                {"date": days[1].isoformat(), "close": 11.0,
                 "quality_status": "staged_unverified"}]}
        report = scan_observed([candidate], start=days[0], end=days[1],
            as_of=datetime(2025, 1, 4, 12, tzinfo=timezone.utc), calendar_name="XPAR")
        self.assertEqual(report["ranked"], [])
        self.assertIn("incomplete exchange-calendar", report["rejected"][0]["reason"])
        factors.assert_not_called()

    @patch("quantedge.scanner.factor_snapshot", return_value={
        "momentum_12_1": 0.1,
        "trend_50_200": 0.02,
        "close_above_sma200": True,
        "annualized_volatility_63d": 0.15,
        "max_drawdown_252d": -0.1,
        "paper_eligible": False,
    })
    @patch("quantedge.scanner.load_history")
    @patch("quantedge.calendar.exchange_sessions")
    def test_calendar_requires_complete_history(self, calendar, load, factors):
        from quantedge.mkd_backtest import Session
        days = [date(2025, 1, 2), date(2025, 1, 3)]
        def make_session(day):
            opening = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)
            close = opening + timedelta(hours=17)
            return Session(day, opening, close, close)
        calendar.return_value = [make_session(day) for day in days]
        candidate = Candidate("a", "test", "EUR")
        kwargs = dict(start=days[0], end=days[1], as_of=calendar.return_value[-1].cutoff,
                      session_close=calendar.return_value[-1].closes_at, calendar_name="XPAR")
        load.return_value = (Bar(days[1], 10, 11),)
        report = scan(None, [candidate], **kwargs)
        self.assertIn("incomplete", report["rejected"][0]["reason"])
        factors.assert_not_called()
        load.return_value = tuple(Bar(day, 10, 11) for day in days)
        report = scan(None, [candidate], **kwargs)
        self.assertEqual(report["ranked"][0]["history_calendar"], "XPAR")
        self.assertEqual(set(load.call_args.kwargs["session_closes"]), set(days))

    @patch("quantedge.scanner.load_history")
    def test_ranking_deduplication_and_rejections(self, load):
        start=date(2025,1,1)
        end=start+timedelta(days=252)
        def history(mult):
            return tuple(Bar(start+timedelta(days=i),1+i*mult,1+i*mult) for i in range(253))
        load.side_effect=[history(1),history(2),ValueError("unqualified")]
        a,b,c=[Candidate(x,"test","EUR") for x in ("a","b","c")]
        result=scan(None,[a,a,b,c],start=start,end=end,as_of=datetime(2026,1,1,tzinfo=timezone.utc),
                    session_close=datetime.combine(end, datetime.min.time(), tzinfo=timezone.utc))
        self.assertEqual([x["instrument_id"] for x in result["ranked"]],["b","a"])
        self.assertEqual(result["unique_candidates"],3)
        self.assertEqual(result["rejected"][0]["instrument_id"],"c")
        self.assertFalse(result["paper_eligible"])
        self.assertTrue(all(row["signal_session"] == end.isoformat() and
                            row["signal_at"] == "2026-01-01T00:00:00+00:00"
                            for row in result["ranked"]))
        self.assertIn("trend_50_200", result["ranked"][0])
        self.assertIn("annualized_volatility_63d", result["ranked"][0])
        self.assertIn("max_drawdown_252d", result["ranked"][0])

    def test_preclose_bar_is_rejected_by_real_history_adapter(self):
        day = date(2025, 1, 2)
        close = datetime(2025, 1, 2, 17, tzinfo=timezone.utc)
        cutoff = datetime(2025, 1, 2, 19, tzinfo=timezone.utc)
        published = datetime(2025, 1, 2, 16, tzinfo=timezone.utc)
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [(day, 10, 11, "EUR", "valid", published, cutoff)]
        candidate = Candidate("00000000-0000-0000-0000-000000000001", "test", "EUR")
        report = scan(connection, [candidate], start=day, end=day, as_of=cutoff,
                      session_close=close)
        self.assertEqual(report["ranked"], [])
        self.assertIn("unqualified", report["rejected"][0]["reason"])

    @patch("quantedge.scanner.load_history", side_effect=ValueError(
        "unqualified MKD history: quality_status=staged_unverified"))
    def test_staged_data_is_excluded_with_provenance(self, load):
        day = date(2025, 1, 2)
        close = datetime(2025, 1, 2, 17, tzinfo=timezone.utc)
        candidate = Candidate("00000000-0000-0000-0000-000000000001", "yahoo", "EUR")
        report = scan(None, [candidate], start=day, end=day,
                      as_of=close, session_close=close)
        self.assertEqual(report["ranked"], [])
        rejected = report["rejected"][0]
        self.assertEqual(rejected["reason_code"], "data_quality")
        self.assertEqual(rejected["quality_status"], "staged_unverified")
        self.assertEqual(rejected["source"], "MarketDataHub")
        load.assert_called_once()

    @patch("quantedge.scanner.load_history", side_effect=ValueError("insufficient or duplicate history"))
    def test_short_history_has_distinct_exclusion_category(self, load):
        day = date(2025, 1, 2)
        close = datetime(2025, 1, 2, 17, tzinfo=timezone.utc)
        candidate = Candidate("00000000-0000-0000-0000-000000000001", "yahoo", "USD")
        report = scan(None, [candidate], start=day, end=day,
                      as_of=close, session_close=close)
        self.assertEqual(report["rejected"][0]["reason_code"], "history_insufficient")
        self.assertIsNone(report["rejected"][0]["quality_status"])
        load.assert_called_once()

    @patch("quantedge.calendar.exchange_sessions")
    def test_calendar_rejects_preclose_warmup_with_real_history_adapter(self, calendar):
        from quantedge.mkd_backtest import Session
        days = [date(2025, 1, 2), date(2025, 1, 3)]
        closes = [datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=17)
                  for day in days]
        calendar.return_value = [Session(day, close - timedelta(hours=8), close, close)
                                 for day, close in zip(days, closes)]
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [
            (days[0], 10, 11, "EUR", "valid", closes[0] - timedelta(hours=1), closes[0]),
            (days[1], 10, 11, "EUR", "valid", closes[1], closes[1]),
        ]
        candidate = Candidate("00000000-0000-0000-0000-000000000001", "test", "EUR")
        report = scan(connection, [candidate], start=days[0], end=days[1],
                      as_of=closes[1], session_close=closes[1], calendar_name="XPAR")
        self.assertEqual(report["ranked"], [])
        self.assertIn("unqualified", report["rejected"][0]["reason"])

    @patch("quantedge.scanner.load_history")
    def test_invalid_close_rejected_before_history_read(self, load):
        day = date(2025, 1, 2)
        cutoff = datetime(2025, 1, 2, 18, tzinfo=timezone.utc)
        for close in (datetime(2025, 1, 2, 19, tzinfo=timezone.utc),
                      datetime(2025, 1, 2, 17),
                      datetime(2025, 1, 1, 17, tzinfo=timezone.utc)):
            with self.subTest(close=close), self.assertRaisesRegex(ValueError, "session close"):
                scan(None, [], start=day, end=day, as_of=cutoff, session_close=close)
        load.assert_not_called()
