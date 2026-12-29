import unittest
from unittest.mock import MagicMock
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4
from quantedge.paper_ledger import initialize, calculate_cash, record_simulated_trade

class LedgerTests(unittest.TestCase):
    def test_snapshot_reads_legacy_schema_without_migration(self):
        from quantedge.paper_ledger import snapshot
        connection=MagicMock()
        cursor=connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect=[("quantedge_paper",),(500,),(False,),(None,),(None,)]
        cursor.fetchall.return_value=[]
        result=snapshot(connection)
        self.assertEqual(result["cash"],"500")
        self.assertEqual(result["positions"],[])
        self.assertIsNone(result["data_warning"])
        self.assertTrue(any("information_schema.columns" in call.args[0]
                            for call in cursor.execute.call_args_list))
        self.assertFalse(any("quality_status='staged_unverified'" in call.args[0]
                             for call in cursor.execute.call_args_list))

    def test_snapshot_surfaces_staged_position_and_pending_signal_warning(self):
        from quantedge.paper_ledger import snapshot
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        instrument, order_id = uuid4(), uuid4()
        cursor.fetchone.side_effect = [("quantedge_paper",), (450,), (True,),
                                       ("qe_paper_pending_order",), ("qe_paper_mark",), None]
        cursor.fetchall.side_effect = [
            [(instrument, 5)], [(instrument, True)],
            [(uuid4(), instrument, "BUY", 5,
              datetime(2026, 12, 8, 18, tzinfo=timezone.utc),
              "staged_unverified", "staged_unverified — simulation PAPER uniquement, non certifiée", "10.00", "0.50", 10)],
            [(order_id, instrument, "BUY", 1, date(2026, 12, 11),
              "staged_unverified", "staged_unverified — simulation PAPER uniquement, non certifiée")],
        ]
        result = snapshot(connection)
        trade = result["recent_trades"][0]
        self.assertEqual((trade["price_eur"], trade["fee_eur"], trade["slippage_bps"]), ("10.00", "0.50", 10))
        self.assertIn("staged_unverified", result["data_warning"])
        self.assertEqual(result["positions"][0]["quality_status"], "staged_unverified")
        self.assertIn("staged_unverified", result["positions"][0]["simulation_warning"])
        self.assertEqual(result["pending_orders"][0]["quality_status"], "staged_unverified")
        self.assertIn("staged_unverified", result["pending_orders"][0]["simulation_warning"])
        self.assertFalse(result["execution_authorized"])
        self.assertFalse(result["live_execution_authorized"])
        self.assertEqual(result["recent_trades"][0]["quality_status"], "staged_unverified")
        self.assertIn("staged_unverified", result["recent_trades"][0]["simulation_warning"])

    def test_execution_time_is_recorded_and_part_of_idempotency(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        event, instrument = uuid4(), uuid4()
        executed = datetime(2020, 1, 2, 16, tzinfo=timezone.utc)
        args = dict(event_id=event, instrument_id=instrument, side="BUY", quantity=1,
                    price=10, fee=0, executed_at=executed, authorized=True,
                    provenance={"source":"MarketDataHub","provider":"yahoo","instrument_id":str(instrument),"currency":"EUR","quality_status":"valid","session_date":"2020-01-02","revision":1,"published_at":"2020-01-02T15:00:00+00:00","first_available_at":"2020-01-02T15:01:00+00:00"})
        cursor.fetchone.side_effect = [("quantedge_paper",), (500,), None, None, (0,)]
        self.assertEqual(record_simulated_trade(connection, **args), "recorded")
        insert = next(call for call in cursor.execute.call_args_list
                      if "INSERT INTO qe_paper_trade" in call.args[0])
        self.assertEqual(insert.args[1][6], executed)
        cursor.fetchone.side_effect = [("quantedge_paper",), (490,),
                                      (instrument, "BUY", 1, 10, 0, executed, 10, 0, 0, "valid", args["provenance"], "")]
        self.assertEqual(record_simulated_trade(connection, **args), "duplicate")
        cursor.fetchone.side_effect = [("quantedge_paper",), (490,),
                                      (instrument, "BUY", 1, 10, 0, executed, 10, 0, 0, "valid", args["provenance"], "")]
        with self.assertRaisesRegex(ValueError, "conflicting event"):
            record_simulated_trade(connection, **dict(args, executed_at=executed + timedelta(hours=1)))

    def test_backdated_new_trade_rejected_before_holdings_or_writes(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        instrument=uuid4()
        cursor.fetchone.side_effect = [("quantedge_paper",), (500,), None, (1,)]
        with self.assertRaisesRegex(ValueError, "chronological order"):
            record_simulated_trade(connection, event_id=uuid4(), instrument_id=instrument,
                                   side="BUY", quantity=1, price=10, fee=0,
                                   executed_at=datetime(2020, 1, 2, tzinfo=timezone.utc),
                                   authorized=True,provenance={"source":"MarketDataHub","provider":"yahoo","instrument_id":str(instrument),"currency":"EUR","quality_status":"valid","session_date":"2020-01-02","revision":1,"published_at":"2020-01-02T00:00:00+00:00","first_available_at":"2020-01-02T00:00:00+00:00"})
        self.assertFalse(any("INSERT INTO qe_paper_trade" in call.args[0]
                             for call in cursor.execute.call_args_list))
        self.assertIsNotNone(connection.transaction.return_value.__exit__.call_args.args[0])

    def test_invalid_execution_time_fails_before_transaction(self):
        connection = MagicMock()
        for value in (datetime(2020, 1, 1), datetime.now(timezone.utc) + timedelta(days=1)):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "execution time"):
                record_simulated_trade(connection, event_id=uuid4(), instrument_id=uuid4(),
                                       side="BUY", quantity=1, price=10, fee=0,
                                       executed_at=value, authorized=True)
        connection.transaction.assert_not_called()
    def test_cash(self):
        self.assertEqual(calculate_cash(500,0,"BUY",3,30,1),409)
        self.assertEqual(calculate_cash(409,3,"SELL",3,35,1),513)
    def test_block_invalid(self):
        for args in [(500,0,"SELL",1,10,0),(500,0,"BUY",51,10,0),(500,0,"BUY",True,10,0)]:
            with self.assertRaises(ValueError):
                calculate_cash(*args)
    def test_wrong_database(self):
        connection=MagicMock()
        cursor=connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value=("market_data_hub",)
        with self.assertRaises(ValueError):
            initialize(connection)
        self.assertEqual(cursor.execute.call_count,1)
