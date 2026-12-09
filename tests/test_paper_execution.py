import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from types import SimpleNamespace
from datetime import date
from quantedge.paper_execution import execute_batch

class ExecutionTests(unittest.TestCase):
    @patch("quantedge.paper_execution.record_simulated_trade")
    def test_same_time_sales_precede_purchases_but_not_earlier_closes(self, record):
        signal = "2020-01-02T18:00:00+00:00"
        intents, fills = [], {}
        for event, side, hour in (("buy", "BUY", 17), ("sale", "SELL", 17),
                                  ("earlier", "BUY", 16)):
            intent = dict(event_id=event, instrument_id=event, side=side, quantity=1,
                          execution_session="2020-01-03", signal_session="2020-01-02",
                          signal_at=signal, calendar=event)
            execution = f"2020-01-03T{hour}:00:00+00:00"
            intents.append(intent)
            fills[event] = dict(instrument_id=event, quality_status="valid", currency="EUR",
                                session="2020-01-03", signal_at=signal, executed_at=execution,
                                available_at=execution, price=10, fee=0, provenance={"source":"MarketDataHub","quality_status":"valid"})
        def calendar(name, *_):
            return [SimpleNamespace(day=date(2020, 1, 2), closes_at=datetime.fromisoformat("2020-01-02T16:00:00+00:00")),
                    SimpleNamespace(day=date(2020, 1, 3), opens_at=datetime.fromisoformat("2020-01-03T08:00:00+00:00"), closes_at=datetime.fromisoformat(fills[name]["executed_at"]))]
        with patch("quantedge.paper_execution.exchange_sessions", side_effect=calendar):
            execute_batch(MagicMock(), intents, fills, authorized=True)
        self.assertEqual([call.kwargs["event_id"] for call in record.call_args_list],
                         ["earlier", "sale", "buy"])

    def test_batch_rejects_mixed_snapshots_and_duplicate_instruments_before_transaction(self):
        signal = "2020-01-02T18:00:00+00:00"
        first = dict(event_id="a", instrument_id="a", side="SELL", quantity=1,
                     execution_session="2020-01-03", signal_session="2020-01-02",
                     signal_at=signal, calendar="test")
        fill = dict(instrument_id="a", quality_status="valid", currency="EUR",
                    session="2020-01-03", signal_at=signal,
                    executed_at="2020-01-03T17:00:00+00:00",
                    available_at="2020-01-03T17:00:00+00:00", price=10, fee=0, provenance={"source":"MarketDataHub","quality_status":"valid"})
        calendar = [SimpleNamespace(day=date(2020, 1, 2), closes_at=datetime.fromisoformat("2020-01-02T16:00:00+00:00")),
                    SimpleNamespace(day=date(2020, 1, 3), opens_at=datetime.fromisoformat("2020-01-03T08:00:00+00:00"), closes_at=datetime.fromisoformat(fill["executed_at"]))]
        cases = [(dict(first, event_id="b"), dict(fill), "duplicate instrument"),
                 (dict(first, event_id="b", instrument_id="b", signal_at="2020-01-02T19:00:00+00:00"),
                  dict(fill, instrument_id="b", signal_at="2020-01-02T19:00:00+00:00"), "mixed batch")]
        for second, second_fill, message in cases:
            connection = MagicMock()
            with self.subTest(message=message), patch("quantedge.paper_execution.exchange_sessions", return_value=calendar):
                with self.assertRaisesRegex(ValueError, message):
                    execute_batch(connection, [first, second], {"a": fill, "b": second_fill}, authorized=True)
                connection.transaction.assert_not_called()

    @patch("quantedge.paper_execution.record_simulated_trade")
    def test_batch_applies_fills_in_execution_time_order(self, record):
        signal = "2020-01-02T18:00:00+00:00"
        intents, fills = [], {}
        for event, hour in (("late", 17), ("early", 16)):
            intent = dict(event_id=event, instrument_id=event, side="BUY", quantity=1,
                          execution_session="2020-01-03", signal_session="2020-01-02",
                          signal_at=signal, calendar=event)
            execution = f"2020-01-03T{hour}:00:00+00:00"
            intents.append(intent)
            fills[event] = dict(instrument_id=event, quality_status="valid", currency="EUR",
                                session="2020-01-03", signal_at=signal, executed_at=execution,
                                available_at=execution, price=10, fee=0, provenance={"source":"MarketDataHub","quality_status":"valid"})
        def calendar(name, *_):
            close = fills[name]["executed_at"]
            return [SimpleNamespace(day=date(2020, 1, 2), closes_at=datetime.fromisoformat("2020-01-02T16:00:00+00:00")),
                    SimpleNamespace(day=date(2020, 1, 3), opens_at=datetime.fromisoformat("2020-01-03T08:00:00+00:00"), closes_at=datetime.fromisoformat(close))]
        with patch("quantedge.paper_execution.exchange_sessions", side_effect=calendar):
            execute_batch(MagicMock(), intents, fills, authorized=True)
        self.assertEqual([call.kwargs["event_id"] for call in record.call_args_list], ["early", "late"])

    def test_future_evidence_rejected_before_transaction(self):
        c = MagicMock()
        now = datetime.now(timezone.utc)
        execution = now - timedelta(days=1)
        signal = execution - timedelta(days=1)
        intent = dict(event_id="a", instrument_id="b", side="BUY", quantity=1,
                      execution_session=execution.date().isoformat(), signal_at=signal.isoformat())
        fill = dict(instrument_id="b", quality_status="valid", currency="EUR",
                    session=intent["execution_session"], signal_at=intent["signal_at"],
                    executed_at=execution.isoformat(), available_at=(now + timedelta(days=1)).isoformat(),
                    price=10, fee=0, provenance={"source":"MarketDataHub","quality_status":"valid"})
        with self.assertRaisesRegex(ValueError, "chronology"):
            execute_batch(c, [intent], {"a": fill}, authorized=True)
        c.transaction.assert_not_called()

    def test_execution_gate(self):
        c=MagicMock()
        with self.assertRaises(ValueError):
            execute_batch(c,[],{})
        c.transaction.assert_not_called()

    @patch("quantedge.paper_execution.record_simulated_trade")
    def test_staged_fill_requires_paper_only_quality_safeguards(self,record):
        signal="2026-11-26T20:00:00+00:00"
        execution="2026-11-27T09:00:00+00:00"
        iid="12345678-1234-5678-1234-567812345678"
        intent=dict(event_id="staged",instrument_id=iid,side="BUY",quantity=1,
                    execution_session="2026-11-27",signal_session="2026-11-26",
                    signal_at=signal,calendar="test")
        provenance={"source":"MarketDataHub","provider":"yahoo","instrument_id":iid,
                    "currency":"EUR","quality_status":"staged_unverified",
                    "session_date":"2026-11-27","revision":1,
                    "published_at":execution,"first_available_at":execution}
        fill=dict(instrument_id=iid,quality_status="staged_unverified",currency="EUR",
                  session="2026-11-27",signal_at=signal,executed_at=execution,
                  available_at=execution,price=10,fee=0,provenance=provenance,
                  paper_simulation_allowed=True,calendar_complete=True,non_future=True,
                  non_stale=True,conflict_free=True,
                  simulation_warning="staged_unverified — PAPER simulation only")
        calendar=[SimpleNamespace(day=date(2026,11,26),closes_at=datetime.fromisoformat("2026-11-26T17:00:00+00:00")),
                  SimpleNamespace(day=date(2026,11,27),opens_at=datetime.fromisoformat("2026-11-27T08:00:00+00:00"),closes_at=datetime.fromisoformat(execution))]
        with patch("quantedge.paper_execution.exchange_sessions",return_value=calendar):
            with self.assertRaisesRegex(ValueError,"safeguards"):
                execute_batch(MagicMock(),[intent],{"staged":dict(fill,conflict_free=False)},authorized=True)
            execute_batch(MagicMock(),[intent],{"staged":fill},authorized=True)
        self.assertTrue(record.call_args.kwargs["sim_only"])
        self.assertEqual(record.call_args.kwargs["quality_status"],"staged_unverified")
        self.assertTrue(record.call_args.kwargs["provenance"]["paper_simulation_only"])
        self.assertIn("staged_unverified",record.call_args.kwargs["simulation_warning"])
    @patch("quantedge.paper_execution.record_simulated_trade")
    def test_qualified_fill(self,record):
        c=MagicMock()
        intent=dict(event_id="a",instrument_id="b",side="BUY",quantity=2,execution_session="2026-11-27",signal_at="2026-11-26T20:00:00+00:00")
        fill=dict(instrument_id="b",quality_status="valid",currency="EUR",session="2026-11-27",signal_at="2026-11-26T20:00:00+00:00",executed_at="2026-11-27T09:00:00+00:00",available_at="2026-11-27T09:00:00+00:00",price=10,fee=1,provenance={"source":"MarketDataHub","quality_status":"valid"})
        intent.update(calendar="test", signal_session="2026-11-26")
        calendar = [SimpleNamespace(day=date(2026, 11, 26), closes_at=datetime.fromisoformat("2026-11-26T17:00:00+00:00")),
                    SimpleNamespace(day=date(2026, 11, 27), opens_at=datetime.fromisoformat("2026-11-27T08:00:00+00:00"), closes_at=datetime.fromisoformat("2026-11-27T09:00:00+00:00"))]
        with patch("quantedge.paper_execution.exchange_sessions", return_value=calendar):
            execute_batch(c,[intent],{"a":fill},authorized=True,slippage_bps=100)
            with self.assertRaisesRegex(ValueError, "calendar"):
                execute_batch(c,[intent],{"a":dict(fill, executed_at="2026-11-27T08:30:00+00:00", available_at="2026-11-27T08:30:00+00:00")},authorized=True)
            with self.assertRaisesRegex(ValueError, "calendar"):
                execute_batch(c,[dict(intent, signal_session="2026-11-25")],{"a":fill},authorized=True)
            with self.assertRaisesRegex(ValueError, "pending confirmation"):
                execute_batch(c,[intent],{"a":dict(fill, ingested_at="2026-11-27T09:01:00+00:00")},authorized=True)
        record.assert_called_once()
        self.assertEqual(record.call_args.kwargs["executed_at"], datetime.fromisoformat(fill["executed_at"]))
        self.assertEqual(record.call_args.kwargs["reference_price"], 10)
        self.assertEqual(str(record.call_args.kwargs["price"]), "10.10000000")
        self.assertEqual(str(record.call_args.kwargs["slippage"]), "0.20000000")
        self.assertEqual(record.call_args.kwargs["slippage_bps"], 100)
        self.assertEqual(record.call_args.kwargs["provenance"]["source"],"MarketDataHub")
        with self.assertRaises(ValueError):
            execute_batch(c,[intent],{"a":dict(fill,quality_status="legacy_unverified")},authorized=True)

    @patch("quantedge.paper_execution.record_simulated_trade")
    def test_rejects_mismatched_or_same_session_signal_before_transaction(self, record):
        c = MagicMock()
        intent = dict(event_id="a", instrument_id="b", side="BUY", quantity=1, execution_session="2026-11-27", signal_at="2026-11-26T20:00:00+00:00")
        fill = dict(instrument_id="b", quality_status="valid", currency="EUR", session="2026-11-27", signal_at=intent["signal_at"], executed_at="2026-11-27T16:00:00+00:00", available_at="2026-11-27T18:00:00+00:00", price=10, fee=0, provenance={"source":"MarketDataHub","quality_status":"valid"})
        cases = [(intent, dict(fill, signal_at="2026-11-26T19:00:00+00:00")), (dict(intent, signal_at="2026-11-27T10:00:00+00:00"), dict(fill, signal_at="2026-11-27T10:00:00+00:00")), (intent, dict(fill, executed_at="2026-11-28T16:00:00+00:00", available_at="2026-11-28T18:00:00+00:00"))]
        for order, quote in cases:
            with self.subTest(quote=quote), self.assertRaises(ValueError):
                execute_batch(c, [order], {"a": quote}, authorized=True)
        c.transaction.assert_not_called()
        record.assert_not_called()
