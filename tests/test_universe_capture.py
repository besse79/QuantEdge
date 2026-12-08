import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from quantedge.universe_capture import approve_snapshot, capture_current_universe
from quantedge.universe_snapshots import load_approved_series


def at(day, hour):
    return datetime.combine(day, datetime.min.time(), timezone.utc).replace(hour=hour)


class Cursor:
    def __init__(self, rows):
        self.rows = rows
        self.row = None
        self.queries = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, params=None):
        self.queries.append(query)
        self.row = ("on",) if query.startswith("SHOW") else None

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.rows


class ReadOnlyConnection:
    def __init__(self, rows, read_only=True):
        self.read_only = read_only
        self.cursor_instance = Cursor(rows)

    def cursor(self):
        return self.cursor_instance


class UniverseCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.snapshot_dir = self.root / "snapshots"
        self.approvals = self.root / "approvals.json"
        self.day = date(2026, 12, 8)
        self.now = at(self.day, 21)
        self.session = SimpleNamespace(day=self.day, closes_at=at(self.day, 18),
                                       cutoff=at(self.day, 20))
        self.rows = [("11111111-1111-4111-8111-111111111111", "ABC", "XNAS", "USD", "yahoo"),
                     ("22222222-2222-4222-8222-222222222222", "DEF", "XNAS", "EUR", "yahoo")]

    def capture(self, rows=None, now=None, session=None, read_only=True):
        connection = ReadOnlyConnection(self.rows if rows is None else rows, read_only=read_only)
        with patch("quantedge.universe_capture.exchange_sessions", return_value=[session or self.session]):
            result = capture_current_universe(connection, mic="XNAS", output_dir=self.snapshot_dir,
                                              now=now or self.now)
        return result, connection

    def test_capture_is_idempotent_and_requires_explicit_hash_approval(self):
        first, connection = self.capture()
        snapshot_path = self.snapshot_dir / "XNAS" / "2026-12-08.json"
        original_bytes = snapshot_path.read_bytes()
        document = json.loads(original_bytes)
        self.assertEqual(document["source_system"], "MarketDataHub")
        self.assertEqual(document["captured_at"], self.now.isoformat())
        self.assertEqual(len(document["members"]), 2)
        self.assertEqual([q.split()[0] for q in connection.cursor_instance.queries], ["SHOW", "SELECT"])
        with self.assertRaisesRegex(FileNotFoundError, "approval registry is unavailable"):
            load_approved_series(self.snapshot_dir, self.approvals, mic="XNAS", sessions=(self.day,))

        later = self.now + timedelta(minutes=5)
        second, _ = self.capture(now=later)
        self.assertEqual(second["status"], "already_captured")
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertEqual(snapshot_path.read_bytes(), original_bytes)

        approved = approve_snapshot(snapshot_dir=self.snapshot_dir, approvals_path=self.approvals,
                                    mic="XNAS", day=self.day, expected_sha256=first["sha256"],
                                    approver="reviewer@example.test", now=later)
        self.assertEqual(approved["status"], "approved")
        series = load_approved_series(self.snapshot_dir, self.approvals, mic="XNAS", sessions=(self.day,))
        self.assertEqual(len(series[self.day]["members"]), 2)
        self.assertEqual(series[self.day]["source_url"], "MarketDataHub")
        self.assertEqual(approve_snapshot(snapshot_dir=self.snapshot_dir, approvals_path=self.approvals,
                                          mic="XNAS", day=self.day, expected_sha256=first["sha256"],
                                          approver="second reviewer", now=later)["status"], "already_approved")

    def test_capture_rejects_read_write_connection_and_empty_universe(self):
        with self.assertRaisesRegex(ValueError, "explicitly read-only"):
            self.capture(read_only=False)
        with self.assertRaisesRegex(ValueError, "no active EUR/USD"):
            self.capture(rows=[])

    def test_capture_rejects_historical_backfill_and_open_session(self):
        yesterday = self.day - timedelta(days=1)
        old = SimpleNamespace(day=yesterday, closes_at=at(yesterday, 18), cutoff=at(yesterday, 20))
        with self.assertRaisesRegex(ValueError, "backfill is prohibited"):
            self.capture(session=old)
        open_session = SimpleNamespace(day=self.day, closes_at=at(self.day, 18), cutoff=at(self.day, 22))
        with self.assertRaisesRegex(ValueError, "not closed and published"):
            self.capture(session=open_session)

    def test_changed_observation_cannot_replace_first_daily_snapshot(self):
        first, _ = self.capture()
        path = self.snapshot_dir / "XNAS" / "2026-12-08.json"
        original = path.read_bytes()
        changed = [self.rows[0]]
        with self.assertRaisesRegex(FileExistsError, "first observation"):
            self.capture(rows=changed, now=self.now + timedelta(minutes=5))
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(first["status"], "captured")

    def test_approval_hash_must_match_and_cannot_precede_capture(self):
        capture, _ = self.capture()
        with self.assertRaisesRegex(ValueError, "does not match"):
            approve_snapshot(snapshot_dir=self.snapshot_dir, approvals_path=self.approvals,
                             mic="XNAS", day=self.day, expected_sha256="0"*64,
                             approver="reviewer", now=self.now+timedelta(minutes=1))
        with self.assertRaisesRegex(ValueError, "must follow"):
            approve_snapshot(snapshot_dir=self.snapshot_dir, approvals_path=self.approvals,
                             mic="XNAS", day=self.day, expected_sha256=capture["sha256"],
                             approver="reviewer", now=self.now-timedelta(minutes=1))


if __name__ == "__main__":
    unittest.main()
