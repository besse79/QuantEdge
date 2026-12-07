import os
import unittest
from unittest.mock import patch
from datetime import datetime, timezone
from uuid import uuid4
from quantedge.paper_cycle import run_cycle
from quantedge.paper_ledger import initialize, snapshot, record_simulated_trade, record_mark

@unittest.skipUnless(os.environ.get("QE_TEST_PAPER_DSN"), "disposable PostgreSQL required")
class CycleIntegration(unittest.TestCase):
    def test_paper_buy_mark_sell_provenance_and_idempotence(self):
        import psycopg
        instrument=uuid4()
        now=datetime.now(timezone.utc)
        day=now.date().isoformat()
        provenance={"source":"MarketDataHub","provider":"yahoo","instrument_id":str(instrument),
                    "currency":"EUR","quality_status":"valid","session_date":day,
                    "revision":1,"published_at":now.isoformat(),"first_available_at":now.isoformat()}
        with psycopg.connect(os.environ["QE_TEST_PAPER_DSN"]) as paper:
            initialize(paper)
            before=snapshot(paper)
            self.assertEqual(before["cash"],"500.00000000")
            self.assertEqual(before["positions"],[])
            buy=dict(event_id=uuid4(),instrument_id=instrument,side="BUY",quantity=2,
                     price="10.10000000",reference_price="10.00000000",slippage="0.20000000",
                     slippage_bps=100,fee=0,executed_at=now,authorized=True,provenance=provenance)
            self.assertEqual(record_simulated_trade(paper,**buy),"recorded")
            self.assertEqual(record_simulated_trade(paper,**buy),"duplicate")
            mark_args=dict(mark_date=now.date(),as_of=now,prices_eur={str(instrument):"11"},
                           provenance={str(instrument):provenance})
            first=record_mark(paper,**mark_args)
            self.assertEqual(first["status"],"recorded")
            self.assertEqual(first["equity"],"501.80000000")
            self.assertEqual(record_mark(paper,**mark_args)["status"],"duplicate")
            sell=dict(event_id=uuid4(),instrument_id=instrument,side="SELL",quantity=2,
                      price="11.88000000",reference_price="12.00000000",slippage="0.24000000",
                      slippage_bps=100,fee=0,executed_at=now,authorized=True,provenance=provenance)
            self.assertEqual(record_simulated_trade(paper,**sell),"recorded")
            after=snapshot(paper)
            self.assertEqual(after["positions"],[])
            self.assertEqual(after["cash"],"503.56000000")
            self.assertEqual(paper.execute("SELECT count(*) FROM qe_paper_trade").fetchone()[0],2)
            self.assertEqual(paper.execute("SELECT count(*) FROM qe_paper_mark").fetchone()[0],1)
            paper.rollback()

    def test_buy_duplicate_sell(self):
        import psycopg
        key=str(uuid4())
        with psycopg.connect(os.environ["QE_TEST_PAPER_DSN"]) as paper:
            initialize(paper)
            before=snapshot(paper)
            for day,positive in [("2026-01-05",True),("2026-01-06",False)]:
                signal_day = "2026-01-02" if positive else "2026-01-05"
                report={"source":"MKD_QUALIFIED_HISTORY","ranked":[dict(instrument_id=key,provider="yahoo",currency="EUR",momentum=1 if positive else -1,close=10,signal_session=signal_day,history_calendar="XPAR", signal_close=signal_day+"T16:30:00+00:00",signal_at=signal_day+"T18:00:00+00:00",research_candidate=positive)],"rejected":[]}
                sessions={key:{"calendar":"XPAR","execution_session":day,"session_close":day+"T16:30:00+00:00","signal_at":signal_day+"T18:00:00+00:00"}}
                fill=dict(instrument_id=key,currency="EUR",quality_status="valid",price=10,fee=0,session=day,signal_at=signal_day+"T18:00:00+00:00",executed_at=day+"T16:30:00+00:00",available_at=day+"T18:00:00+00:00",provenance={"source":"MarketDataHub","provider":"fixture","instrument_id":key,"currency":"EUR","quality_status":"valid","session_date":day,"revision":1,"published_at":day+"T16:30:00+00:00","first_available_at":day+"T16:30:00+00:00"})
                with patch("quantedge.paper_cycle.load_fill",return_value=fill):
                    args=dict(as_of=datetime(2026,1,7,tzinfo=timezone.utc),fx_provider="yahoo",universe_verified=True,authorized=True)
                    result=run_cycle(None,paper,report,{key},sessions,**args)
                    self.assertEqual(result["status"],"recorded")
                    self.assertEqual(result["orders"][0]["side"],"BUY" if positive else "SELL")
                    self.assertEqual(run_cycle(None,paper,report,{key},sessions,**args)["status"],"duplicate")
            self.assertEqual(snapshot(paper),before)
            paper.rollback()
