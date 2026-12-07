import unittest
from dataclasses import replace
from datetime import date, datetime, timezone

from quantedge.portfolio_backtest import PortfolioBar, SignalSnapshot, run_portfolio_backtest


def rows(iid, opens, closes, *, quality="valid", currency="EUR"):
    days=(date(2026,1,2),date(2026,1,5),date(2026,1,6))
    out=[]
    for day,op,close in zip(days,opens,closes):
        op_at=datetime.combine(day,datetime.min.time(),timezone.utc).replace(hour=8)
        cl_at=datetime.combine(day,datetime.min.time(),timezone.utc).replace(hour=16)
        published=cl_at.replace(hour=17)
        out.append(PortfolioBar(instrument_id=iid,day=day,open=op,close=close,
            open_at=op_at,close_at=cl_at,currency=currency,fx_eur_rate=1.0,
            fx_source="MarketDataHub",fx_quality_status="valid",fx_revision=1,
            fx_session_date=day,fx_published_at=published,fx_first_available_at=published,
            source="MarketDataHub",quality_status=quality,revision=1,
            published_at=published,first_available_at=published,
            session_complete=True,calendar="XEUR"))
    return out


class PortfolioBacktestTests(unittest.TestCase):
    def test_multi_asset_buy_mark_sell_uses_next_open_and_costs(self):
        bars={"A":rows("A",[10,10,13],[10,12,13]),
              "B":rows("B",[20,20,20],[20,20,20])}
        signals=(SignalSnapshot(date(2026,1,2),datetime.fromisoformat("2026-01-02T17:30:00+00:00"),{"A":0.25,"B":-0.1}),
                 SignalSnapshot(date(2026,1,5),datetime.fromisoformat("2026-01-05T17:30:00+00:00"),{"A":-0.1,"B":-0.2}))
        result=run_portfolio_backtest(bars,signals,as_of=datetime.fromisoformat("2026-01-07T00:00:00+00:00"),
            fee_per_order=1,slippage_bps=100,
            benchmark_eur={bar.day:bar for bar in rows("SPY",[100,101,102],[100,101,102])})
        self.assertEqual([(t.side,t.day,t.quantity) for t in result["trades"]],
                         [("BUY",date(2026,1,5),9),("SELL",date(2026,1,6),9)])
        self.assertEqual(result["trades"][0].price_eur,10.1)
        self.assertEqual(result["trades"][1].price_eur,12.87)
        self.assertEqual(result["snapshots"][1].positions,{"A":9})
        self.assertAlmostEqual(result["metrics"]["final_equity_eur"],522.93)
        self.assertIn("excess_return",result["metrics"])

    def test_missing_session_and_legacy_fail_closed(self):
        base={"A":rows("A",[10,10,10],[10,10,10]),"B":rows("B",[10,10,10],[10,10,10])}
        cutoff=datetime.fromisoformat("2026-01-07T00:00:00+00:00")
        with self.assertRaisesRegex(ValueError,"shared-session"):
            run_portfolio_backtest({**base,"B":base["B"][:-1]},(),as_of=cutoff)
        with self.assertRaisesRegex(ValueError,"legacy_unverified"):
            run_portfolio_backtest({"A":rows("A",[10]*3,[10]*3,quality="legacy_unverified")},(),as_of=cutoff)

    def test_staged_requires_explicit_paper_warning(self):
        bars={"A":rows("A",[10]*3,[10]*3,quality="staged_unverified")}
        args=dict(as_of=datetime.fromisoformat("2026-01-07T00:00:00+00:00"))
        with self.assertRaisesRegex(ValueError,"explicit PAPER"):
            run_portfolio_backtest(bars,(),**args)
        result=run_portfolio_backtest(bars,(),allow_staged_simulation=True,**args)
        self.assertIn("staged_unverified",result["data_warning"])

    def test_signal_cannot_use_bar_published_after_signal_cutoff(self):
        history=rows("A",[10]*3,[10]*3)
        history[0]=replace(history[0],published_at=datetime.fromisoformat("2026-01-02T18:00:00+00:00"),
                           first_available_at=datetime.fromisoformat("2026-01-02T18:00:00+00:00"))
        bars={"A":history}
        late=SignalSnapshot(date(2026,1,2),datetime.fromisoformat("2026-01-02T17:30:00+00:00"),{"A":1})
        with self.assertRaisesRegex(ValueError,"unavailable at its information cutoff"):
            run_portfolio_backtest(bars,(late,),as_of=datetime.fromisoformat("2026-01-07T00:00:00+00:00"))


if __name__ == "__main__":
    unittest.main()
