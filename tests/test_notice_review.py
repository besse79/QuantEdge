import unittest
from quantedge.v2.notice_review import reconcile_notice


class Notice(unittest.TestCase):
    def setUp(self):
        day = "2026-12-22"
        self.data = dict(original=["A", "B"], fund=["B", "C"], effective="2026-12-21",
                         fund_date="2026-12-21", session=day, cutoff=day+"T23:36:00Z",
                         observed=day+"T21:00:00Z",
                         changes=[dict(symbol="A", action="Deletion"),
                                  dict(symbol="C", action="Addition")],
                         listings=[dict(symbol=k, instrument_id=k, currency="USD", session=day,
                                        valid_from=day+"T20:00:00Z", captured_at=day+"T23:15:00Z")
                                   for k in ("B", "C")])

    def test_derivative_only(self):
        result = reconcile_notice(**self.data)
        self.assertEqual(result["original"], ["A", "B"])
        self.assertFalse(result["membership_verified"])
        self.assertFalse(result["execution_authorized"])

    def test_missing_duplicate_unavailable(self):
        for changes in [dict(fund_date="2026-12-18"), dict(original=["B", "C"]),
                        dict(fund=["B", "C", "D"]), dict(listings=[]),
                        dict(observed="2026-12-23T00:00:00Z"),
                        dict(listings=self.data["listings"]*2)]:
            with self.assertRaises(ValueError):
                reconcile_notice(**dict(self.data, **changes))
