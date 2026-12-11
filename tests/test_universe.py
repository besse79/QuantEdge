import unittest
from datetime import date, datetime, timezone
from unittest.mock import MagicMock
from uuid import uuid4

from quantedge.universe import verify_current_membership


class CurrentMembershipTests(unittest.TestCase):
    def setUp(self):
        self.instrument = uuid4()
        self.member = {"symbol": "TEST", "mic": "XPAR", "currency": "EUR"}
        self.manifest = {"markets": {"EURONEXT": [self.member]}}
        self.as_of = datetime(2026, 12, 10, 18, tzinfo=timezone.utc)
        self.connection = MagicMock()
        self.cursor = self.connection.cursor.return_value.__enter__.return_value

    def test_current_active_identity_must_match_approved_membership(self):
        self.cursor.fetchall.return_value = [(self.instrument, date(2020, 1, 1), None, "active")]
        result = verify_current_membership(
            self.connection, self.manifest, as_of=self.as_of, provider="yahoo",
            expected_ids={str(self.instrument)})
        identity = result[("TEST", "XPAR", "EUR")]
        self.assertEqual(identity["instrument_id"], str(self.instrument))
        self.assertEqual(identity["valid_from"], "2020-01-01")
        self.assertEqual(identity["valid_to"], None)
        sql, params = self.cursor.execute.call_args.args
        self.assertIn("i.asset_type IN ('equity','stock')", sql)
        self.assertEqual(params, ("yahoo", "TEST", "XPAR", "EUR"))

    def test_expired_suspended_or_missing_identity_fails_closed(self):
        fixtures = [
            [],
            [(self.instrument, date(2020, 1, 1), date(2026, 12, 10), "active")],
            [(self.instrument, date(2020, 1, 1), None, "suspended")],
        ]
        for rows in fixtures:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.cursor.fetchall.return_value = rows
                verify_current_membership(
                    self.connection, self.manifest, as_of=self.as_of, provider="yahoo",
                    expected_ids={str(self.instrument)})

    def test_ambiguous_identity_fails_closed(self):
        self.cursor.fetchall.return_value = [
            (self.instrument, date(2020, 1, 1), None, "active"),
            (uuid4(), date(2020, 1, 1), None, "active")]
        with self.assertRaisesRegex(ValueError, "no longer uniquely active"):
            verify_current_membership(
                self.connection, self.manifest, as_of=self.as_of, provider="yahoo",
                expected_ids={str(self.instrument)})

    def test_mapped_instrument_cannot_change_after_approval(self):
        self.cursor.fetchall.return_value = [(uuid4(), date(2020, 1, 1), None, "active")]
        with self.assertRaisesRegex(ValueError, "differs from approved snapshot"):
            verify_current_membership(
                self.connection, self.manifest, as_of=self.as_of, provider="yahoo",
                expected_ids={str(self.instrument)})

    def test_two_manifest_members_cannot_alias_to_one_instrument(self):
        manifest = {"markets": {"EURONEXT": [
            self.member, {"symbol": "ALIAS", "mic": "XPAR", "currency": "EUR"}]}}
        self.cursor.fetchall.side_effect = [
            [(self.instrument, date(2020, 1, 1), None, "active")],
            [(self.instrument, date(2020, 1, 1), None, "active")],
        ]
        with self.assertRaisesRegex(ValueError, "differs from approved snapshot"):
            verify_current_membership(
                self.connection, manifest, as_of=self.as_of, provider="yahoo",
                expected_ids={str(self.instrument)})


if __name__ == "__main__":
    unittest.main()
