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

    def test_implied_rates_are_not_payment_rates(self):
        from quantedge.v2.diagnostic import reconcile_distributions
        revisions = [dict(day=d, before="0.45", after="0.46") for d in ("2026-01-02", "2026-02-02")]
        groups = [dict(identity=("id", "X", "XAMS", "EUR"),
                       adjustment_authorized=False, revisions=revisions)]
        terms = {("X", "XAMS", r["day"]): dict(currency="USD", amount="0.25",
                 old_shares="2", new_shares="1", kind="capital_repayment",
                 instrument_id="id", source="https://issuer.example") for r in revisions}
        result = reconcile_distributions(groups, terms)
        self.assertEqual(result[0]["implied_eur_per_usd"], ["0.9000", "0.9200"])
        self.assertFalse(result[0]["payment_fx_verified"])
        self.assertFalse(result[0]["paper_eligible"])
        revisions[1]["after"] = "0.47"
        with self.assertRaises(ValueError):
            reconcile_distributions(groups, terms)

    def test_partial_right_window_and_conflict(self):
        from unittest.mock import patch
        days = ["2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23"]
        secondary = {k: dict(open=1, close=1, high=1, low=1, volume=10) for k in days}
        primary = {k: v.copy() for k, v in secondary.items() if k != days[2]}
        with patch("quantedge.v2.diagnostic.Table") as table:
            table.return_value.rows = {k: secondary[k] for k in days[:4]}
            result = quote_gap(primary, "", days[2], date(2026, 12, 22))
            self.assertEqual(result["pending"], days[4:])
            self.assertFalse(result["approved"])
            table.return_value.rows = secondary
            self.assertEqual(quote_gap(primary, "", days[2], date(2026, 12, 23))["status"],
                             "FOUR_ANCHORS")
            primary[days[-1]]["volume"] += 1
            with self.assertRaises(ValueError):
                quote_gap(primary, "", days[2], date(2026, 12, 23))
