import os
import unittest
import json
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from datetime import date, datetime, timezone
from uuid import uuid4
from quantedge.paper_cycle import run_cycle
from quantedge.paper_ledger import initialize, snapshot, record_simulated_trade, record_mark

@unittest.skipUnless(os.environ.get("QE_TEST_PAPER_DSN"), "disposable PostgreSQL required")
class CycleIntegration(unittest.TestCase):
    def _fixture_cycle(self, paper, fixture, cycle):
        instrument = fixture["instrument_id"]
        signal_day = date.fromisoformat(cycle["signal_session"])
        execution_day = date.fromisoformat(cycle["execution_session"])
        signal_at = cycle["signal_at"]
        provenance = {
            "source": "MarketDataHub", "provider": fixture["provider"],
            "instrument_id": instrument, "currency": fixture["currency"],
            "quality_status": "valid", "session_date": cycle["execution_session"],
            "revision": 1, "published_at": cycle["execution_close"],
            "first_available_at": cycle["available_at"],
        }
        fill = {
            "instrument_id": instrument, "quality_status": "valid", "currency": "EUR",
            "session": cycle["execution_session"], "signal_at": signal_at,
            "executed_at": cycle["execution_close"], "available_at": cycle["available_at"],
            "price": cycle["execution_price"], "reference_price": cycle["execution_price"],
            "fee": "0", "provenance": provenance,
        }
        report = {
            "source": "MKD_QUALIFIED_HISTORY", "rejected": [],
            "ranked": [{
                "instrument_id": instrument, "provider": fixture["provider"],
                "currency": fixture["currency"], "momentum": float(cycle["momentum"]),
                "close": float(cycle["signal_price"]), "research_candidate": cycle["research_candidate"],
                "signal_session": cycle["signal_session"], "signal_close": cycle["signal_close"],
                "signal_at": signal_at, "history_calendar": fixture["calendar"],
            }],
        }
        sessions = {instrument: {
            "calendar": fixture["calendar"], "signal_at": signal_at,
            "session_close": cycle["execution_close"],
            "execution_session": cycle["execution_session"],
        }}
        with patch("quantedge.paper_cycle.eur_rate", return_value=Decimal("1")), \
             patch("quantedge.paper_cycle.load_fill", return_value=fill):
            return run_cycle(None, paper, report, {instrument}, sessions,
                as_of=datetime.fromisoformat(cycle["as_of"]), fx_provider=fixture["provider"],
                universe_verified=True, authorized=True)

    def test_frozen_history_completes_buy_mark_sell_idempotently(self):
        import psycopg
        fixture_path = Path(__file__).parent / "fixtures/paper_cycle_history.json"
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
        with psycopg.connect(os.environ["QE_TEST_PAPER_DSN"]) as paper:
            initialize(paper)
            before = snapshot(paper)
            self.assertEqual(before["cash"], "500.00000000")
            self.assertEqual(before["positions"], [])
            first = fixture["cycles"][0]
            buy = self._fixture_cycle(paper, fixture, first)
            self.assertEqual(buy["status"], "recorded")
            self.assertEqual(buy["orders"][0]["side"], "BUY")
            self.assertEqual(buy["mark"]["status"], "recorded")
            self.assertEqual(buy["mark"]["equity"], "500.00000000")
            self.assertEqual(self._fixture_cycle(paper, fixture, first)["status"], "duplicate")
            middle = snapshot(paper)
            self.assertEqual(middle["cash"], "400.00000000")
            self.assertEqual(middle["positions"], [{"instrument_id": fixture["instrument_id"], "quantity": 10}])

            second = fixture["cycles"][1]
            sell = self._fixture_cycle(paper, fixture, second)
            self.assertEqual(sell["status"], "recorded")
            self.assertEqual(sell["orders"][0]["side"], "SELL")
            self.assertEqual(sell["mark"]["status"], "recorded")
            self.assertEqual(sell["mark"]["positions"], [])
            self.assertEqual(sell["mark"]["equity"], "510.00000000")
            self.assertEqual(self._fixture_cycle(paper, fixture, second)["status"], "duplicate")
            after = snapshot(paper)
            self.assertEqual(after["cash"], "510.00000000")
            self.assertEqual(after["positions"], [])
            self.assertEqual(paper.execute("SELECT count(*) FROM qe_paper_trade").fetchone()[0], 2)
            self.assertEqual(paper.execute("SELECT count(*) FROM qe_paper_mark").fetchone()[0], 2)
            self.assertEqual(paper.execute("SELECT count(*) FROM qe_paper_cycle").fetchone()[0], 2)
            paper.rollback()

    def test_invalid_staged_execution_rolls_back_cycle_and_ledger(self):
        import psycopg
        fixture_path = Path(__file__).parent / "fixtures/paper_cycle_history.json"
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
        cycle = fixture["cycles"][0]
        instrument = fixture["instrument_id"]
        signal_day = date.fromisoformat(cycle["signal_session"])
        close = datetime.fromisoformat(cycle["execution_close"])
        signal_at = cycle["signal_at"]
        report = {"source": "MKD_QUALIFIED_HISTORY", "rejected": [], "ranked": [{
            "instrument_id": instrument, "provider": fixture["provider"], "currency": "EUR",
            "momentum": float(cycle["momentum"]), "close": float(cycle["signal_price"]),
            "research_candidate": True, "signal_session": cycle["signal_session"],
            "signal_close": cycle["signal_close"], "signal_at": signal_at,
            "history_calendar": fixture["calendar"],
        }]}
        sessions = {instrument: {"calendar": fixture["calendar"], "signal_at": signal_at,
            "session_close": cycle["execution_close"], "execution_session": cycle["execution_session"]}}
        staged_fill = {"instrument_id": instrument, "quality_status": "staged_unverified",
            "currency": "EUR", "session": cycle["execution_session"], "signal_at": signal_at,
            "executed_at": cycle["execution_close"], "available_at": cycle["available_at"],
            "price": cycle["execution_price"], "fee": "0", "provenance": {}}
        with psycopg.connect(os.environ["QE_TEST_PAPER_DSN"]) as paper:
            initialize(paper)
            before = snapshot(paper)
            with patch("quantedge.paper_cycle.eur_rate", return_value=Decimal("1")), \
                 patch("quantedge.paper_cycle.load_fill", return_value=staged_fill), \
                 self.assertRaisesRegex(ValueError, "staged fill failed PAPER simulation safeguards"):
                run_cycle(None, paper, report, {instrument}, sessions,
                    as_of=datetime.fromisoformat(cycle["as_of"]), fx_provider=fixture["provider"],
                    universe_verified=True, authorized=True)
            self.assertEqual(snapshot(paper), before)
            self.assertEqual(paper.execute("SELECT count(*) FROM qe_paper_trade").fetchone()[0], 0)
            self.assertEqual(paper.execute("SELECT count(*) FROM qe_paper_mark").fetchone()[0], 0)
            self.assertFalse(paper.execute("""SELECT EXISTS(
                SELECT 1 FROM information_schema.tables
                WHERE table_schema=current_schema() AND table_name='qe_paper_cycle')""").fetchone()[0])
            paper.rollback()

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
