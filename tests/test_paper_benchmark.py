import json
import os
import tempfile
import unittest
from datetime import date, datetime, timezone
from unittest.mock import MagicMock
from uuid import uuid4

from quantedge.paper_benchmark import load_benchmark_policy, resolve_benchmarks


class PaperBenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.as_of = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
        self.identity = {
            "instrument_id": str(uuid4()), "symbol": "BMK", "mic": "XNYS",
            "provider": "yahoo", "currency": "USD",
        }

    def document(self, *, currency="USD"):
        return {
            "schema_version": 1,
            "source": "operator_approved_quantedge_paper_benchmarks",
            "approved_by": "founder-approved-policy",
            "approved_at": "2026-12-10T12:00:00+00:00",
            "benchmarks": {"XNYS": {currency: dict(self.identity,
                currency=currency)}},
        }

    def write_policy(self, document, *, mode=0o600):
        tmp = tempfile.NamedTemporaryFile(mode="w", delete=False)
        try:
            json.dump(document, tmp)
            tmp.close()
            os.chmod(tmp.name, mode)
            return tmp.name
        except Exception:
            tmp.close()
            raise

    def test_loads_explicit_private_per_market_currency_map(self):
        path = self.write_policy(self.document())
        try:
            policy = load_benchmark_policy(path, as_of=self.as_of)
        finally:
            os.unlink(path)
        self.assertEqual(len(policy["sha256"]), 64)
        self.assertEqual(policy["document"]["benchmarks"]["XNYS"]["USD"]["mic"], "XNYS")

    def test_rejects_missing_approval_invalid_currency_and_public_permissions(self):
        invalid = self.document()
        invalid.pop("approved_by")
        path = self.write_policy(invalid)
        try:
            with self.assertRaisesRegex(ValueError, "approval provenance"):
                load_benchmark_policy(path, as_of=self.as_of)
        finally:
            os.unlink(path)
        path = self.write_policy(self.document(currency="GBP"))
        try:
            with self.assertRaisesRegex(ValueError, "currency keys"):
                load_benchmark_policy(path, as_of=self.as_of)
        finally:
            os.unlink(path)
        path = self.write_policy(self.document(), mode=0o644)
        try:
            with self.assertRaisesRegex(ValueError, "private regular file"):
                load_benchmark_policy(path, as_of=self.as_of)
        finally:
            os.unlink(path)

    def test_missing_market_currency_mapping_fails_before_mkd_read(self):
        path = self.write_policy(self.document())
        try:
            policy = load_benchmark_policy(path, as_of=self.as_of)
        finally:
            os.unlink(path)
        connection = MagicMock()
        with self.assertRaisesRegex(ValueError, "missing for market/currency"):
            resolve_benchmarks(connection, policy, market_mic="XPAR",
                               currencies={"EUR"}, as_of=self.as_of)
        connection.cursor.assert_not_called()

    def test_resolves_configured_active_mkd_identity(self):
        path = self.write_policy(self.document())
        try:
            policy = load_benchmark_policy(path, as_of=self.as_of)
        finally:
            os.unlink(path)
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [(
            self.identity["instrument_id"], self.identity["symbol"], "XNYS",
            "USD", "yahoo", date(2020, 1, 1), None, "active")]
        result = resolve_benchmarks(connection, policy, market_mic="XNYS",
                                    currencies={"USD"}, as_of=self.as_of)
        self.assertEqual(result["USD"].instrument_id, self.identity["instrument_id"])
        self.assertEqual(result["USD"].identity["instrument_status"], "active")
        self.assertEqual(result["USD"].identity["benchmark_policy"]["sha256"],
                         policy["sha256"])

    def test_rejects_inactive_or_ambiguous_mkd_identity(self):
        path = self.write_policy(self.document())
        try:
            policy = load_benchmark_policy(path, as_of=self.as_of)
        finally:
            os.unlink(path)
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [(
            self.identity["instrument_id"], self.identity["symbol"], "XNYS",
            "USD", "yahoo", date(2020, 1, 1), None, "inactive")]
        with self.assertRaisesRegex(ValueError, "not a unique active MKD identity"):
            resolve_benchmarks(connection, policy, market_mic="XNYS",
                               currencies={"USD"}, as_of=self.as_of)
        cursor.fetchall.return_value.append(cursor.fetchall.return_value[0])
        with self.assertRaisesRegex(ValueError, "not a unique active MKD identity"):
            resolve_benchmarks(connection, policy, market_mic="XNYS",
                               currencies={"USD"}, as_of=self.as_of)


if __name__ == "__main__":
    unittest.main()
