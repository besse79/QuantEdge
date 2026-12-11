import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, Mock
from uuid import uuid4

from quantedge.observed_execution import load_daily_marks, load_open_confirmation
from quantedge.calendar import exchange_sessions
from quantedge.pending_paper_cycle import run_eod_paper_cycle


class ObservedExecutionTests(unittest.TestCase):
    def setUp(self):
        self.instrument = uuid4()
        self.signal_at = datetime(2026, 12, 7, 18, 0, tzinfo=timezone.utc)
        session = exchange_sessions("XPAR", date(2026, 12, 8), date(2026, 12, 8))[0]
        self.session = session
        self.order = {
            "instrument_id": str(self.instrument), "provider": "yahoo",
            "currency": "EUR", "calendar": "XPAR",
            "signal_session": date(2026, 12, 7), "submitted_at": self.signal_at,
            "execution_session": date(2026, 12, 8),
        }
        self.published = session.closes_at.replace(minute=35)
        self.available = session.closes_at.replace(minute=40)
        self.ingested = session.closes_at.replace(minute=42)
        self.recorded = self.available.replace(minute=45)

    def connection(self, row, corporate_actions=()):
        connection = MagicMock()
        cursor_context = MagicMock()
        cursor = cursor_context.__enter__.return_value
        connection.cursor.return_value = cursor_context
        cursor.fetchmany.return_value = [] if row is None else [row]
        cursor.fetchone.side_effect = ["public.corporate_actions", (4,)]
        cursor.fetchall.return_value = list(corporate_actions)
        return connection

    def bar(self, *, quality="staged_unverified", published=None, available=None):
        return ("10.25", "11.00", "10.00", "10.80", 1000, "EUR", quality,
                published or self.published, available or self.available,
                self.ingested, 4)

    def test_fill_time_is_open_but_observation_and_recording_are_later(self):
        observed = load_open_confirmation(
            self.connection(self.bar()), self.order, recorded_at=self.recorded,
            allow_staged_simulation=True)
        self.assertEqual(observed["execution_at"], self.session.opens_at)
        self.assertEqual(observed["first_available_at"], self.available)
        self.assertEqual(observed["ingested_at"], self.ingested)
        self.assertEqual(observed["confirmation_recorded_at"], self.recorded)
        self.assertEqual(observed["recorded_at"], self.recorded)
        self.assertLess(self.order["submitted_at"], observed["execution_at"])
        self.assertLess(observed["execution_at"], observed["first_available_at"])
        self.assertLessEqual(observed["first_available_at"], observed["ingested_at"])
        self.assertLessEqual(observed["ingested_at"], observed["recorded_at"])
        self.assertTrue(observed["provenance"]["confirmed_after_execution"])
        self.assertEqual(observed["provenance"]["quality_status"], "staged_unverified")
        self.assertIn("staged_unverified", observed["simulation_warning"])

    def test_usd_fill_uses_qualified_ecb_fx_not_equity_bar_provider(self):
        from decimal import Decimal
        from unittest.mock import patch
        order = dict(self.order, currency="USD")
        row = list(self.bar())
        row[5] = "USD"
        connection = self.connection(tuple(row))
        with patch("quantedge.observed_execution.eur_rate",
                   return_value=Decimal("0.92")) as fx:
            observed = load_open_confirmation(
                connection, order, recorded_at=self.recorded,
                allow_staged_simulation=True)
        fx.assert_called_once_with(connection, "USD", day=order["execution_session"],
                                   as_of=self.session.opens_at, provider="ecb")
        self.assertEqual(observed["provenance"]["fx_provider"], "ecb")

    def test_missing_bar_stays_pending_without_fill(self):
        self.assertIsNone(load_open_confirmation(
            self.connection(None), self.order, recorded_at=self.recorded,
            allow_staged_simulation=True))

    def test_unqualified_first_bar_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "unqualified"):
            load_open_confirmation(
                self.connection(self.bar(quality="rejected")), self.order,
                recorded_at=self.recorded, allow_staged_simulation=True)

    def test_visible_corporate_action_blocks_simulated_fill(self):
        connection = self.connection(self.bar(), [(
            self.instrument, self.order["execution_session"],
            self.recorded - timedelta(hours=2),
            self.recorded - timedelta(hours=1))])
        with self.assertRaisesRegex(ValueError, "corporate action blocks"):
            load_open_confirmation(connection, self.order, recorded_at=self.recorded,
                                   allow_staged_simulation=True)

    def test_staged_bar_requires_explicit_paper_simulation(self):
        with self.assertRaisesRegex(ValueError, "staged_unverified simulation is disabled"):
            load_open_confirmation(
                self.connection(self.bar()), self.order, recorded_at=self.recorded,
                allow_staged_simulation=False)

    def test_first_unopened_session_is_required(self):
        later = dict(self.order, submitted_at=datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc))
        with self.assertRaisesRegex(ValueError, "first unopened session"):
            load_open_confirmation(self.connection(self.bar()), later,
                                   recorded_at=self.recorded,
                                   allow_staged_simulation=True)

    def test_observation_must_be_published_after_session_close_and_before_recording(self):
        bad = self.bar(published=self.session.closes_at.replace(minute=20))
        with self.assertRaisesRegex(ValueError, "invalid EOD confirmation provenance"):
            load_open_confirmation(self.connection(bad), self.order,
                                   recorded_at=self.recorded,
                                   allow_staged_simulation=True)

    def test_incomplete_report_cannot_fill_or_queue_pending_orders(self):
        report = {"source": "MKD_PAPER_SIMULATION_HISTORY",
                  "paper_simulation_only": True, "certified": False,
                  "paper_eligible": False, "ranked": [], "rejected": []}
        with self.assertRaisesRegex(ValueError, "incomplete simulation universe"):
            run_eod_paper_cycle(None, None, report, {str(self.instrument)},
                                as_of=self.recorded, allow_staged_simulation=True,
                                authorized=True)

    def test_unqualified_report_cannot_fill_or_queue_pending_orders(self):
        report = {"source": "MKD_PAPER_SIMULATION_HISTORY",
                  "paper_simulation_only": True, "certified": False,
                  "paper_eligible": False, "ranked": [],
                  "rejected": [{"reason_code": "data_quality"}]}
        with self.assertRaisesRegex(ValueError, "complete simulation-only MKD report"):
            run_eod_paper_cycle(None, None, report, {str(self.instrument)},
                                as_of=self.recorded, allow_staged_simulation=True,
                                authorized=True)

    def test_staged_signal_quality_remains_visible_in_valid_daily_mark(self):
        mark_day = date(2026, 12, 10)
        session = exchange_sessions("XPAR", mark_day, mark_day)[0]
        published = session.closes_at.replace(minute=40)
        available = session.closes_at.replace(minute=41)
        ingested = session.closes_at.replace(minute=42)
        as_of = session.closes_at.replace(minute=45)
        connection = MagicMock()
        cursor_context = MagicMock()
        cursor = cursor_context.__enter__.return_value
        connection.cursor.return_value = cursor_context
        cursor.fetchmany.return_value = [
            (mark_day, "12.00", "EUR", "valid", published, available, ingested, 3)]
        cursor.fetchone.side_effect = ["public.corporate_actions", (4,)]
        cursor.fetchall.return_value = []
        marks = load_daily_marks(connection, {
            str(self.instrument): {"calendar": "XPAR", "provider": "yahoo",
                "currency": "EUR", "position_quality_status": "staged_unverified"},
        }, as_of=as_of, allow_staged_simulation=True)
        self.assertEqual(marks["quality_status"], "staged_unverified")
        self.assertIn("staged_unverified", marks["simulation_warning"])
        item = marks["provenance"][str(self.instrument)]
        self.assertEqual(item["quality_status"], "valid")
        self.assertEqual(item["position_quality_status"], "staged_unverified")
        self.assertTrue(item["position_paper_simulation_only"])
        self.assertIn("staged_unverified", item["position_simulation_warning"])

    def test_usd_mark_uses_qualified_ecb_fx(self):
        from decimal import Decimal
        from unittest.mock import patch
        mark_day = date(2026, 12, 10)
        session = exchange_sessions("XPAR", mark_day, mark_day)[0]
        published = session.closes_at.replace(minute=40)
        available = session.closes_at.replace(minute=41)
        ingested = session.closes_at.replace(minute=42)
        as_of = session.closes_at.replace(minute=45)
        connection = MagicMock()
        cursor_context = MagicMock()
        cursor = cursor_context.__enter__.return_value
        connection.cursor.return_value = cursor_context
        cursor.fetchmany.return_value = [
            (mark_day, "12.00", "USD", "valid", published, available, ingested, 3)]
        cursor.fetchone.side_effect = ["public.corporate_actions", (4,)]
        cursor.fetchall.return_value = []
        with patch("quantedge.observed_execution.eur_rate",
                   return_value=Decimal("0.92")) as fx:
            marks = load_daily_marks(connection, {
                str(self.instrument): {"calendar": "XPAR", "provider": "yahoo",
                    "currency": "USD"},
            }, as_of=as_of)
        fx.assert_called_once_with(connection, "USD", day=mark_day, as_of=as_of,
                                   provider="ecb")
        item = marks["provenance"][str(self.instrument)]
        self.assertEqual(item["fx_provider"], "ecb")
        self.assertFalse(item["live_execution_authorized"])

    def test_action_since_position_open_blocks_later_daily_mark(self):
        mark_day = date(2026, 12, 10)
        session = exchange_sessions("XPAR", mark_day, mark_day)[0]
        as_of = session.closes_at.replace(minute=45)
        connection = MagicMock()
        cursor_context = MagicMock()
        cursor = cursor_context.__enter__.return_value
        connection.cursor.return_value = cursor_context
        cursor.fetchone.side_effect = ["public.corporate_actions", (4,)]
        cursor.fetchall.return_value = [(
            self.instrument, date(2026, 12, 9),
            as_of - timedelta(days=1),
            as_of - timedelta(days=1) + timedelta(minutes=1))]
        with self.assertRaisesRegex(ValueError, "corporate action blocks portfolio mark"):
            load_daily_marks(connection, {
                str(self.instrument): {"calendar": "XPAR", "provider": "yahoo",
                    "currency": "EUR", "position_start": date(2026, 12, 9)},
            }, as_of=as_of)


if __name__ == "__main__":
    unittest.main()
