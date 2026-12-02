import unittest
from datetime import date
from quantedge.backtest import Bar, backtest


def d(day):
    return date(2026, 11, day)


class PointInTimeBacktestTests(unittest.TestCase):
    def setUp(self):
        self.bars = [Bar(d(16), 10, 11), Bar(d(17), 20, 21), Bar(d(18), 30, 31)]

    def test_next_open_not_signal_day_close(self):
        result = backtest(self.bars, {d(16): True}, initial_cash=100, sizing="execution_open")
        self.assertEqual([(t.day, t.price, t.quantity) for t in result.trades], [(d(17), 20, 5)])
        self.assertEqual(result.snapshots[0].quantity, 0)

    def test_default_sizing_does_not_resize_at_next_open(self):
        bars = [Bar(d(16), 10, 10), Bar(d(17), 12, 12)]
        result = backtest(bars, {d(16): True}, initial_cash=100)
        self.assertEqual(result.trades, ())
        self.assertEqual(result.snapshots[-1].cash, 100)

    def test_signal_close_sizing_is_fixed_before_open(self):
        bars = [Bar(d(16), 10, 10), Bar(d(17), 8, 9)]
        result = backtest(bars, {d(16): True}, initial_cash=100, fee_per_order=1,
                          sizing="signal_close")
        self.assertEqual((result.trades[0].quantity, result.trades[0].price), (9, 8))
        self.assertEqual(result.snapshots[-1].cash, 27)

    def test_signal_close_sizing_skips_gap_up_without_resizing(self):
        bars = [Bar(d(16), 10, 10), Bar(d(17), 12, 12)]
        result = backtest(bars, {d(16): True}, initial_cash=100, sizing="signal_close")
        self.assertEqual(result.trades, ())
        self.assertEqual(result.snapshots[-1].cash, 100)

    def test_signal_close_sizing_requires_observed_signal_bar(self):
        with self.assertRaisesRegex(ValueError, "bar for every signal"):
            backtest(self.bars, {d(15): True}, sizing="signal_close")

    def test_signal_in_missing_bar_gap_executes_at_next_open(self):
        bars = [Bar(d(16), 10, 11), Bar(d(19), 20, 21)]
        result = backtest(bars, {d(17): True}, initial_cash=100, sizing="execution_open")
        self.assertEqual([(t.day, t.quantity) for t in result.trades], [(d(19), 5)])

    def test_latest_gap_signal_wins_without_same_day_lookahead(self):
        bars = [Bar(d(16), 10, 11), Bar(d(19), 20, 21), Bar(d(20), 30, 31)]
        result = backtest(bars, {d(16): True, d(18): False, d(19): True}, initial_cash=100, sizing="execution_open")
        self.assertEqual([(t.day, t.quantity) for t in result.trades], [(d(20), 3)])

    def test_future_signal_never_executes(self):
        self.assertFalse(backtest(self.bars, {d(19): True}, sizing="execution_open").trades)

    def test_exit_uses_following_open(self):
        result = backtest(self.bars, {d(16): True, d(17): False}, initial_cash=100, sizing="execution_open")
        self.assertEqual([(t.side, t.day) for t in result.trades], [("BUY", d(17)), ("SELL", d(18))])
        self.assertEqual(result.snapshots[-1].cash, 150)

    def test_fees_and_no_negative_cash(self):
        result = backtest(self.bars, {d(16): True}, initial_cash=100, fee_per_order=1, sizing="execution_open")
        self.assertEqual(result.trades[0].quantity, 4)
        self.assertEqual(result.snapshots[1].cash, 19)

    def test_decimal_prices_and_fees_use_exact_budget(self):
        bars = [Bar(d(16), 0.1, 0.1), Bar(d(17), 0.1, 0.1),
                Bar(d(18), 0.2, 0.2)]
        result = backtest(bars, {d(16): True, d(17): False},
                          initial_cash=0.31, fee_per_order=0.01)
        self.assertEqual([(t.side, t.quantity) for t in result.trades],
                         [("BUY", 3), ("SELL", 3)])
        self.assertEqual(result.snapshots[1].cash, 0.0)
        self.assertEqual(result.snapshots[2].cash, 0.59)

    def test_decimal_gap_does_not_make_exactly_affordable_order_fail(self):
        bars = [Bar(d(16), 0.1, 0.1), Bar(d(17), 0.1, 0.1)]
        for sizing in ("signal_close", "execution_open"):
            with self.subTest(sizing=sizing):
                result = backtest(bars, {d(16): True}, initial_cash=0.3,
                                  sizing=sizing)
                self.assertEqual(result.execution_decisions[0].outcome, "filled")
                self.assertEqual(result.trades[0].quantity, 3)
                self.assertEqual(result.snapshots[-1].cash, 0.0)

    def test_exit_fee_cannot_create_negative_cash(self):
        bars = [Bar(d(16), 10, 10), Bar(d(17), 90, 90), Bar(d(18), 1, 1)]
        with self.assertRaisesRegex(ValueError, "exit fee"):
            backtest(bars, {d(16): True, d(17): False}, initial_cash=100, fee_per_order=10, sizing="execution_open")

    def test_nonfinite_portfolio_valuation_rejected(self):
        bars = [Bar(d(16), 1, 1), Bar(d(17), 1, 1e308)]
        with self.assertRaisesRegex(ValueError, "nonfinite portfolio valuation"):
            backtest(bars, {d(16): True}, sizing="execution_open")

    def test_nonfinite_position_quantity_rejected(self):
        bars = [Bar(d(16), 1, 1), Bar(d(17), 1e-320, 1)]
        with self.assertRaisesRegex(ValueError, "nonfinite position quantity"):
            backtest(bars, {d(16): True}, sizing="execution_open")

    def test_invalid_prices_rejected(self):
        with self.assertRaises(ValueError):
            backtest([Bar(d(16), 0, 10)], {})

    def test_duplicate_or_unsorted_days_rejected(self):
        with self.assertRaises(ValueError):
            backtest([self.bars[1], self.bars[0]], {})

    def test_boolean_cash_and_fee_rejected(self):
        with self.assertRaisesRegex(ValueError, "initial_cash"):
            backtest(self.bars, {}, initial_cash=True)
        with self.assertRaisesRegex(ValueError, "fee_per_order"):
            backtest(self.bars, {}, fee_per_order=False)

    def test_invalid_fee_rejected(self):
        with self.assertRaises(ValueError):
            backtest(self.bars, {}, fee_per_order=-1)

    def test_intraday_bar_rejected(self):
        from datetime import datetime
        with self.assertRaisesRegex(ValueError, "calendar dates"):
            backtest([Bar(datetime(2026, 11, 16, 12), 10, 11)], {})

    def test_intraday_signal_rejected(self):
        from datetime import datetime
        with self.assertRaisesRegex(ValueError, "signals must map dates"):
            backtest(self.bars, {datetime(2026, 11, 16, 12): True})


class PriceTypeTests(unittest.TestCase):
    def test_boolean_price_rejected(self):
        with self.assertRaisesRegex(ValueError, "OHLC"):
            backtest([Bar(d(16), True, 10)], {})


if __name__ == "__main__":
    unittest.main()
