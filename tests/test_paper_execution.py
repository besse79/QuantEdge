import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from quantedge.paper_execution import execute_batch

class ExecutionTests(unittest.TestCase):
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
                    price=10, fee=0)
        with self.assertRaisesRegex(ValueError, "chronology"):
            execute_batch(c, [intent], {"a": fill}, authorized=True)
        c.transaction.assert_not_called()

    def test_execution_gate(self):
        c=MagicMock()
        with self.assertRaises(ValueError):
            execute_batch(c,[],{})
        c.transaction.assert_not_called()
    @patch("quantedge.paper_execution.record_simulated_trade")
    def test_qualified_fill(self,record):
        c=MagicMock()
        intent=dict(event_id="a",instrument_id="b",side="BUY",quantity=2,execution_session="2026-11-27",signal_at="2026-11-26T20:00:00+00:00")
        fill=dict(instrument_id="b",quality_status="valid",currency="EUR",session="2026-11-27",signal_at="2026-11-26T20:00:00+00:00",executed_at="2026-11-27T09:00:00+00:00",available_at="2026-11-27T09:01:00+00:00",price=10,fee=1)
        execute_batch(c,[intent],{"a":fill},authorized=True)
        record.assert_called_once()
        with self.assertRaises(ValueError):
            execute_batch(c,[intent],{"a":dict(fill,quality_status="legacy_unverified")},authorized=True)

    @patch("quantedge.paper_execution.record_simulated_trade")
    def test_rejects_mismatched_or_same_session_signal_before_transaction(self, record):
        c = MagicMock()
        intent = dict(event_id="a", instrument_id="b", side="BUY", quantity=1, execution_session="2026-11-27", signal_at="2026-11-26T20:00:00+00:00")
        fill = dict(instrument_id="b", quality_status="valid", currency="EUR", session="2026-11-27", signal_at=intent["signal_at"], executed_at="2026-11-27T16:00:00+00:00", available_at="2026-11-27T18:00:00+00:00", price=10, fee=0)
        cases = [(intent, dict(fill, signal_at="2026-11-26T19:00:00+00:00")), (dict(intent, signal_at="2026-11-27T10:00:00+00:00"), dict(fill, signal_at="2026-11-27T10:00:00+00:00")), (intent, dict(fill, executed_at="2026-11-28T16:00:00+00:00", available_at="2026-11-28T18:00:00+00:00"))]
        for order, quote in cases:
            with self.subTest(quote=quote), self.assertRaises(ValueError):
                execute_batch(c, [order], {"a": quote}, authorized=True)
        c.transaction.assert_not_called()
        record.assert_not_called()
