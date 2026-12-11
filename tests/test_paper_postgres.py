import os
import unittest
from datetime import datetime, timezone
from uuid import uuid4
from quantedge.paper_ledger import initialize, snapshot, record_simulated_trade

@unittest.skipUnless(os.environ.get("QE_TEST_PAPER_DSN"),"disposable PostgreSQL required")
class PostgresLedgerTests(unittest.TestCase):
    def test_roundtrip(self):
        import psycopg
        with psycopg.connect(os.environ["QE_TEST_PAPER_DSN"]) as conn:
            initialize(conn)
            before=snapshot(conn)
            instrument,event=uuid4(),uuid4()
            executed_at = datetime.now(timezone.utc)
            args=dict(event_id=event,instrument_id=instrument,side="BUY",quantity=2,price=10,fee=1,executed_at=executed_at,authorized=True,provenance={"source":"MarketDataHub","provider":"yahoo","instrument_id":str(instrument),"currency":"EUR","quality_status":"valid","session_date":executed_at.date().isoformat(),"revision":1,"published_at":executed_at.isoformat(),"first_available_at":executed_at.isoformat()})
            self.assertEqual(record_simulated_trade(conn,**args),"recorded")
            self.assertEqual(record_simulated_trade(conn,**args),"duplicate")
            self.assertEqual(float(snapshot(conn)["cash"]),float(before["cash"])-21)
            with self.assertRaises(ValueError):
                record_simulated_trade(conn,**dict(args,quantity=3))
            self.assertEqual(record_simulated_trade(conn,event_id=uuid4(),instrument_id=instrument,side="SELL",quantity=2,price=11,fee=1,executed_at=executed_at,authorized=True,provenance=args["provenance"]),"recorded")
            after = snapshot(conn)
            self.assertEqual(after["cash"],before["cash"])
            self.assertEqual(after["positions"],before["positions"])
            self.assertEqual(len(after["recent_trades"]),2)
            conn.rollback()
