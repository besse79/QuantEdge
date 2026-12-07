import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch
from quantedge.mkd_backtest import Session, run_mkd_backtest

class ValidationRegression(unittest.TestCase):
    def run_case(self, currency):
        return run_mkd_backtest(None, instrument_id="x", provider="x",
            currency=currency, history_start=date(2026,1,2),
            sessions=[Session(date(2026,1,2), datetime(2026,1,2,9,tzinfo=timezone.utc),
                              datetime(2026,1,2,18,tzinfo=timezone.utc),
                              datetime(2026,1,2,17,tzinfo=timezone.utc))],
            signal=lambda *_: None)

    @patch("quantedge.mkd_backtest.load_history")
    def test_currency_rejected_before_read(self, load):
        with self.assertRaisesRegex(ValueError, "unsupported currency"):
            self.run_case("GBP")
        load.assert_not_called()

    @patch("quantedge.mkd_backtest.load_history", return_value=[])
    def test_empty_history(self, load):
        with self.assertRaisesRegex(ValueError, "missing qualified execution session"):
            self.run_case("EUR")
