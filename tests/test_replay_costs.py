from dataclasses import replace
from unittest import TestCase
from test_portfolio_backtest import rows, SignalSnapshot, run_portfolio_backtest, datetime


class ReplayCosts(TestCase):
    def simulate(self, prices=None, **options):
        bars = prices or {key: rows(key, [10]*3, [10]*3) for key in "AB"}
        first, second, _ = bars["A"]
        return run_portfolio_backtest(
            bars, [SignalSnapshot(first.day, first.published_at, {"A":1}),
                   SignalSnapshot(second.day, second.published_at, {"B":1})],
            as_of=datetime.fromisoformat("2026-01-07T00:00:00Z"), **options)

    def test_integer_slippage_budget(self):
        result = self.simulate(slippage_bps=10, max_positions=1)
        self.assertEqual([(t.side,t.quantity) for t in result["trades"]], [("BUY",9),("SELL",9)])
        m = result["metrics"]
        self.assertAlmostEqual(m["gross_return_same_fills"], 0)
        self.assertAlmostEqual(m["total_return"], -0.18/500)
        self.assertAlmostEqual(m["slippage_eur"], 0.18)
        self.assertEqual(m["average_holding_days"], 1)
        self.assertEqual(m["average_order_eur"], 90)
        self.assertEqual(m["blocked_entries"]["capacity"], 1)

    def test_no_increase_after_gap(self):
        prices = {"A": rows("A", [10,11,10], [10]*3), "B": rows("B", [10]*3,[10]*3)}
        m = self.simulate(prices)["metrics"]
        self.assertEqual(m["blocked_entries"]["opening_cap"], 1)
        self.assertIsNone(m["average_holding_days"])
        self.assertEqual(m["trade_count"], 1)

    def test_lower_nav_after_sale(self):
        prices = {"A": rows("A", [10,10,5], [10,10,5]), "B": rows("B", [10]*3,[10]*3)}
        m = self.simulate(prices)["metrics"]
        self.assertEqual(m["blocked_entries"]["opening_cap"], 1)
        self.assertEqual(m["trade_count"], 2)

    def test_asynchronous_open_rejected(self):
        prices = {key: rows(key, [10]*3, [10]*3) for key in "AB"}
        b = prices["B"][1]
        prices["B"][1] = replace(b, open_at=b.open_at.replace(hour=9))
        self.assertRaisesRegex(ValueError, "session times", self.simulate, prices)

    def test_same_fill_costs(self):
        for flag in [True,False]:
            m = self.simulate(fee_per_order=0.5, slippage_bps=5, fractional=flag)["metrics"]
            self.assertAlmostEqual(500*(m["gross_return_same_fills"]-m["total_return"]),
                                   m["fees_eur"]+m["slippage_eur"])
            self.assertAlmostEqual(m["fees_eur"], 0.5*m["trade_count"])
            self.assertAlmostEqual(m["slippage_eur"], 500*m["turnover"]*0.0005)
            self.assertTrue(0 < m["average_exposure"] < 1)

    def test_release_identity(self):
        from quantedge.api import _release
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as tmp:
            root = Path(tmp)/("a"*40)
            root.mkdir()
            self.assertIsNone(_release(root))
            marker = root/"SOURCE_SHA"
            marker.write_text("b"*40)
            self.assertIsNone(_release(root))
            marker.write_text(root.name)
            self.assertEqual(_release(root),root.name)
