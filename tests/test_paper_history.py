import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock
from uuid import uuid4

from quantedge.calendar import exchange_sessions
from quantedge.mkd_history import load_paper_history
from quantedge.scanner import Candidate, scan_paper_simulation


class PaperHistoryTests(unittest.TestCase):
    def setUp(self):
        self.instrument = str(uuid4())
        self.day = date(2026, 12, 10)
        self.close = datetime(2026, 12, 10, 16, 30, tzinfo=timezone.utc)
        self.cutoff = datetime(2026, 12, 10, 20, 0, tzinfo=timezone.utc)
        self.row = (self.day, 10, 12, 9, 11, 1000, "EUR", "staged_unverified",
                    self.close, self.close + timedelta(minutes=5),
                    self.close + timedelta(minutes=6), 7)
        self.connection = MagicMock()
        self.cursor = self.connection.cursor.return_value.__enter__.return_value
        self.args = dict(
            instrument_id=self.instrument, provider="yahoo", currency="EUR",
            start=self.day, end=self.day, as_of=self.cutoff,
            session_closes={self.day: self.close}, end_session_close=self.close,
            allow_staged_simulation=True)

    def candidate(self):
        return Candidate(self.instrument, "yahoo", "EUR", {
            "instrument_id": self.instrument, "symbol": "TEST", "mic": "XPAR",
            "currency": "EUR", "provider": "yahoo", "instrument_status": "active",
            "valid_from": "2020-01-01", "valid_to": None,
            "valid_at": self.cutoff.isoformat(),
        })

    def benchmark(self, **overrides):
        instrument = str(uuid4())
        identity = {
            "instrument_id": instrument, "symbol": "BMK", "mic": "XPAR",
            "currency": "EUR", "provider": "yahoo", "instrument_status": "active",
            "valid_from": "2020-01-01", "valid_to": None,
            "valid_at": self.cutoff.isoformat(),
            "benchmark_policy": {
                "source": "operator_approved_quantedge_paper_benchmarks",
                "approved_by": "test-approver",
                "approved_at": (self.cutoff - timedelta(days=1)).isoformat(),
                "sha256": "a" * 64, "market_mic": "XPAR",
            },
        }
        identity.update(overrides)
        return Candidate(instrument, "yahoo", "EUR", identity)

    def test_explicit_staged_opt_in_retains_ohlcv_and_all_provenance_times(self):
        self.cursor.fetchall.return_value = [self.row]
        history = load_paper_history(self.connection, **self.args)
        bar = history[0]
        self.assertEqual(bar["quality_status"], "staged_unverified")
        self.assertEqual((bar["open"], bar["high"], bar["low"], bar["close"]),
                         (10, 12, 9, 11))
        self.assertEqual(bar["volume"], 1000)
        self.assertEqual(bar["revision"], 7)
        self.assertLessEqual(bar["published_at"], bar["first_available_at"])
        self.assertLessEqual(bar["first_available_at"], bar["ingested_at"])
        self.assertLessEqual(bar["ingested_at"], self.cutoff)
        sql, params = self.cursor.execute.call_args.args
        self.assertIn("open, high, low, close, volume", sql)
        self.assertIn("ingested_at <= %s", sql)
        self.assertEqual(params[-3:], (self.cutoff, self.cutoff, self.cutoff))
        self.connection.commit.assert_not_called()

    def test_staged_data_requires_explicit_opt_in(self):
        self.cursor.fetchall.return_value = [self.row]
        with self.assertRaisesRegex(ValueError, "explicit PAPER simulation opt-in"):
            load_paper_history(self.connection,
                **dict(self.args, allow_staged_simulation=False))

    def test_missing_volume_invalid_ohlc_and_legacy_quality_are_rejected(self):
        invalid_rows = (
            self.row[:5] + (None,) + self.row[6:],
            self.row[:2] + (8,) + self.row[3:],
            self.row[:7] + ("legacy_unverified",) + self.row[8:],
        )
        for row in invalid_rows:
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.cursor.fetchall.return_value = [row]
                load_paper_history(self.connection, **self.args)

    def test_unavailable_or_out_of_order_ingestion_is_rejected(self):
        future_ingest = self.row[:10] + (self.cutoff + timedelta(seconds=1),) + self.row[11:]
        out_of_order = self.row[:10] + (self.row[9] - timedelta(seconds=1),) + self.row[11:]
        for row in (future_ingest, out_of_order):
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.cursor.fetchall.return_value = [row]
                load_paper_history(self.connection, **self.args)

    def test_strategy_ranks_only_complete_current_calendar_history(self):
        end = self.day
        start = end - timedelta(days=550)
        sessions = exchange_sessions("XPAR", start, end)
        self.assertEqual(sessions[-1].day, end)
        rows = []
        for index, session in enumerate(sessions):
            close = 10 + index
            quality = "staged_unverified" if index == len(sessions) - 1 else "valid"
            published = session.closes_at + timedelta(minutes=30)
            rows.append((session.day, close - 1, close + 1, close - 2, close,
                         1000, "EUR", quality, published,
                         published + timedelta(minutes=1),
                         published + timedelta(minutes=2), 1))
        candidate_rows = [row[:7] + ("valid",) + row[8:] for row in rows]
        self.cursor.fetchall.side_effect = [rows, candidate_rows, []]
        self.cursor.fetchone.side_effect = ["public.corporate_actions", (4,)]
        candidate = self.candidate()
        report = scan_paper_simulation(
            self.connection, [candidate], start=start, end=end,
            as_of=self.cutoff, session_close=sessions[-1].closes_at,
            calendar_name="XPAR", allow_staged_simulation=True,
            benchmarks_by_currency={"EUR": self.benchmark()})
        self.assertEqual(report["rejected"], [])
        self.assertEqual(len(report["ranked"]), 1)
        signal = report["ranked"][0]
        self.assertGreater(signal["momentum"], 0)
        self.assertTrue(signal["research_candidate"])
        self.assertTrue(signal["paper_simulation_only"])
        self.assertFalse(signal["paper_eligible"])
        self.assertEqual(signal["quality_status"], "staged_unverified")
        self.assertIn("staged_unverified", signal["simulation_warning"])
        self.assertTrue(signal["signal_provenance"]["paper_simulation_only"])
        self.assertEqual(len(signal["signal_provenance"]["revisions"]), len(sessions))
        self.assertIn("volume", signal["signal_provenance"]["revisions"][-1])
        self.assertEqual(signal["signal_provenance"]["quality_status"], "staged_unverified")
        self.assertEqual(signal["signal_provenance"]["corporate_action_check"]["status"],
                         "no_visible_actions")
        self.assertEqual(signal["signal_provenance"]["benchmark"]["symbol"], "BMK")
        self.assertTrue(signal["paper_data_checks"]["benchmark_complete"])
        from quantedge.pending_paper_cycle import _validated_simulation_report
        accepted = _validated_simulation_report(
            report, {self.instrument}, allow_staged_simulation=True)
        self.assertEqual(accepted[0]["instrument_id"], self.instrument)
        self.assertTrue(accepted[0]["paper_simulation_candidate"])

        missing_action_evidence = MagicMock()
        missing_cursor = missing_action_evidence.cursor.return_value.__enter__.return_value
        missing_cursor.fetchall.return_value = rows
        missing_cursor.fetchone.return_value = None
        blocked = scan_paper_simulation(
            missing_action_evidence, [candidate], start=start, end=end,
            as_of=self.cutoff, session_close=sessions[-1].closes_at,
            calendar_name="XPAR", allow_staged_simulation=True,
            benchmarks_by_currency={"EUR": self.benchmark()})
        self.assertEqual(blocked["ranked"], [])
        self.assertIn("corporate-action history unavailable", blocked["rejected"][0]["reason"])

        action_evidence = MagicMock()
        action_cursor = action_evidence.cursor.return_value.__enter__.return_value
        action_cursor.fetchall.side_effect = [rows, rows, [(
            self.instrument, end,
            self.cutoff - timedelta(hours=2),
            self.cutoff - timedelta(hours=1))]]
        action_cursor.fetchone.side_effect = ["public.corporate_actions", (4,)]
        blocked = scan_paper_simulation(
            action_evidence, [candidate], start=start, end=end,
            as_of=self.cutoff, session_close=sessions[-1].closes_at,
            calendar_name="XPAR", allow_staged_simulation=True,
            benchmarks_by_currency={"EUR": self.benchmark()})
        self.assertEqual(blocked["ranked"], [])
        self.assertIn("visible corporate action", blocked["rejected"][0]["reason"])

        incomplete_action_evidence = MagicMock()
        incomplete_cursor = incomplete_action_evidence.cursor.return_value.__enter__.return_value
        incomplete_cursor.fetchall.side_effect = [rows, rows, [(self.instrument, end, None, None)]]
        incomplete_cursor.fetchone.side_effect = ["public.corporate_actions", (4,)]
        blocked = scan_paper_simulation(
            incomplete_action_evidence, [candidate], start=start, end=end,
            as_of=self.cutoff, session_close=sessions[-1].closes_at,
            calendar_name="XPAR", allow_staged_simulation=True,
            benchmarks_by_currency={"EUR": self.benchmark()})
        self.assertEqual(blocked["ranked"], [])
        self.assertIn("corporate-action history unavailable", blocked["rejected"][0]["reason"])

    def test_stale_or_incomplete_histories_produce_no_signal(self):
        end = self.day
        start = end - timedelta(days=550)
        sessions = exchange_sessions("XPAR", start, end)
        rows = []
        for index, session in enumerate(sessions):
            close = 10 + index
            published = session.closes_at + timedelta(minutes=30)
            rows.append((session.day, close - 1, close + 1, close - 2, close,
                         1000, "EUR", "staged_unverified", published,
                         published + timedelta(minutes=1),
                         published + timedelta(minutes=2), 1))
        candidate = self.candidate()
        for bad_rows in (rows[:-1], rows[:-2] + rows[-1:]):
            with self.subTest(last_day=bad_rows[-1][0]):
                self.cursor.fetchall.side_effect = [rows, bad_rows]
                report = scan_paper_simulation(
                    self.connection, [candidate], start=start, end=end,
                    as_of=self.cutoff, session_close=sessions[-1].closes_at,
                    calendar_name="XPAR", allow_staged_simulation=True,
                    benchmarks_by_currency={"EUR": self.benchmark()})
                self.assertEqual(report["ranked"], [])
                self.assertEqual(len(report["rejected"]), 1)

    def test_missing_and_cross_currency_benchmark_maps_reject_before_data_read(self):
        candidate = self.candidate()
        base = dict(start=self.day, end=self.day, as_of=self.cutoff,
                    session_close=self.close, calendar_name="XPAR",
                    allow_staged_simulation=True)
        report = scan_paper_simulation(self.connection, [candidate], **base)
        self.assertEqual(report["ranked"], [])
        self.assertIn("approved PAPER benchmark mapping", report["rejected"][0]["reason"])
        wrong = Candidate(str(uuid4()), "yahoo", "USD", self.benchmark().identity)
        report = scan_paper_simulation(
            self.connection, [candidate], **base,
            benchmarks_by_currency={"USD": wrong})
        self.assertEqual(report["ranked"], [])
        self.assertIn("same-currency PAPER benchmark", report["rejected"][0]["reason"])
        self.cursor.fetchall.assert_not_called()

    def test_incomplete_benchmark_calendar_rejects_candidate(self):
        end = self.day
        start = end - timedelta(days=550)
        sessions = exchange_sessions("XPAR", start, end)
        rows = []
        for index, session in enumerate(sessions):
            px = 10 + index
            published = session.closes_at + timedelta(minutes=30)
            rows.append((session.day, px-1, px+1, px-2, px, 1000, "EUR", "valid",
                         published, published+timedelta(minutes=1),
                         published+timedelta(minutes=2), 1))
        self.cursor.fetchall.return_value = rows[:-1]
        report = scan_paper_simulation(
            self.connection, [self.candidate()], start=start, end=end,
            as_of=self.cutoff, session_close=sessions[-1].closes_at,
            calendar_name="XPAR", allow_staged_simulation=True,
            benchmarks_by_currency={"EUR": self.benchmark()})
        self.assertEqual(report["ranked"], [])
        self.assertIn("benchmark history is stale, incomplete, or shallow",
                      report["rejected"][0]["reason"])

    def test_benchmark_quality_and_provenance_remain_staged_and_hashed(self):
        end = self.day
        start = end - timedelta(days=550)
        sessions = exchange_sessions("XPAR", start, end)
        rows = []
        for index, session in enumerate(sessions):
            px = 10 + index
            published = session.closes_at + timedelta(minutes=30)
            quality = "staged_unverified" if index == len(sessions)-1 else "valid"
            rows.append((session.day, px-1, px+1, px-2, px, 1000, "EUR", quality,
                         published, published+timedelta(minutes=1),
                         published+timedelta(minutes=2), 1))
        candidate_rows = [row[:7] + ("valid",) + row[8:] for row in rows]
        self.cursor.fetchall.side_effect = [rows, candidate_rows, []]
        self.cursor.fetchone.side_effect = ["public.corporate_actions", (4,)]
        report = scan_paper_simulation(
            self.connection, [self.candidate()], start=start, end=end,
            as_of=self.cutoff, session_close=sessions[-1].closes_at,
            calendar_name="XPAR", allow_staged_simulation=True,
            benchmarks_by_currency={"EUR": self.benchmark()})
        self.assertEqual(len(report["ranked"]), 1)
        row = report["ranked"][0]
        self.assertEqual(row["quality_status"], "staged_unverified")
        self.assertIn("staged_unverified", row["simulation_warning"])
        self.assertEqual(row["signal_provenance"]["benchmark"]["quality_status"],
                         "staged_unverified")
        self.assertEqual(len(row["signal_provenance"]["benchmark"]["sha256"]), 64)
        from quantedge.pending_paper_cycle import _validated_simulation_report
        _validated_simulation_report(report, {self.instrument}, allow_staged_simulation=True)


if __name__ == "__main__":
    unittest.main()
