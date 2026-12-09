import unittest
from datetime import date, datetime, timezone
from unittest.mock import MagicMock, Mock
from uuid import uuid4

from quantedge.observed_execution import load_open_confirmation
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

    def connection(self, row):
        connection = MagicMock()
        cursor_context = MagicMock()
        cursor = cursor_context.__enter__.return_value
        connection.cursor.return_value = cursor_context
        cursor.fetchmany.return_value = [] if row is None else [row]
        return connection

    def bar(self, *, quality="staged_unverified", published=None, available=None):
        return ("10.25", "10.80", "EUR", quality,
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

    def test_missing_bar_stays_pending_without_fill(self):
        self.assertIsNone(load_open_confirmation(
            self.connection(None), self.order, recorded_at=self.recorded,
            allow_staged_simulation=True))

    def test_unqualified_first_bar_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "unqualified"):
            load_open_confirmation(
                self.connection(self.bar(quality="rejected")), self.order,
                recorded_at=self.recorded, allow_staged_simulation=True)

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


if __name__ == "__main__":
    unittest.main()
