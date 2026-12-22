from datetime import date
import unittest
from quantedge.v2.diagnostic import block_conflicts, dividend_changes, quote_gap


class DiagnosticTests(unittest.TestCase):
    def test_conflict_never_removed(self):
        members = [dict(wiki=True, dataset=True, spy_proxy=False, mkd_candidate="a")]
        report = dict(execution_authorized=False, individual=0, rows=[])
        with self.assertRaises(ValueError):
            block_conflicts(report, members)
        report["rows"].append(dict(id="a", data=["SOURCE_NOT_APPROVED"], upper=None))
        block_conflicts(report, members)
        self.assertEqual(report["rows"][0]["data"],
                         ["SOURCE_NOT_APPROVED", "MEMBERSHIP_SOURCE_CONFLICT"])
        report["individual"] = 1
        with self.assertRaises(ValueError):
            block_conflicts(report, members)

    def test_revision_quarantined(self):
        def batch(scale):
            return {("id", "X", "XAMS", "EUR", "dividends", i):
                    dict(effective_date=str(i), values=dict(amount=i*scale)) for i in [1, 2]}
        group, = dividend_changes(batch(1), batch(2))
        self.assertTrue(group["common_multiplier"])
        self.assertFalse(group["adjustment_authorized"])
        self.assertEqual(dividend_changes(batch(1), batch(1)), [])

    def test_never_fill_closure_or_replace(self):
        for day in ("2025-12-24", "2025-12-31"):
            self.assertEqual(quote_gap({}, "", day, date(2026, 1, 1))["status"], "SOURCE_CLOSED")
            with self.assertRaises(ValueError):
                quote_gap({day: {}}, "", day, date(2026, 1, 1))
