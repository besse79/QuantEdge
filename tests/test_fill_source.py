import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from quantedge.fill_source import load_fill

class FillTests(unittest.TestCase):
    def test_ambiguous_latest_revision_is_rejected_before_fx(self):
        c = MagicMock()
        cursor = c.cursor.return_value.__enter__.return_value
        cutoff = datetime.fromisoformat("2026-11-27T18:00:00+00:00")
        intent = dict(instrument_id="a", signal_at="2026-11-26T20:00:00+00:00",
                      session_close="2026-11-27T16:30:00+00:00", execution_session="2026-11-27")
        cursor.fetchmany.return_value = [(10, "USD", "valid", cutoff, cutoff, 1),
                                         (11, "USD", "valid", cutoff, cutoff, 2)]
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            load_fill(c, intent, provider="test", fx_provider="test", as_of=cutoff)
        self.assertIn("WITH TIES", cursor.execute.call_args.args[0])
        self.assertEqual(cursor.execute.call_count, 1)

    def test_future_cutoff_rejected_before_query(self):
        c = MagicMock()
        intent = dict(instrument_id="a", signal_at="2026-11-26T20:00:00+00:00",
                      session_close="2026-11-27T16:30:00+00:00", execution_session="2026-11-27")
        with self.assertRaisesRegex(ValueError, "chronology"):
            load_fill(c, intent, provider="test", fx_provider="test",
                      as_of=datetime.now(timezone.utc) + timedelta(days=1))
        c.cursor.assert_not_called()

    def test_qualified_close_and_missing(self):
        c=MagicMock()
        cursor=c.cursor.return_value.__enter__.return_value
        t=datetime.fromisoformat("2026-11-27T18:00:00+00:00")
        intent=dict(instrument_id="a",signal_at="2026-11-26T20:00:00+00:00",session_close="2026-11-27T16:30:00+00:00",execution_session="2026-11-27")
        cursor.fetchmany.return_value=[(10,"EUR","valid",t,t,1)]
        self.assertEqual(load_fill(c,intent,provider="test",fx_provider="test",as_of=t)["price"],"10.00000000")
        cursor.fetchmany.return_value=[]
        with self.assertRaises(ValueError):
            load_fill(c,intent,provider="test",fx_provider="test",as_of=t)

    def test_rejects_wrong_session_or_same_session_signal_without_query(self):
        c = MagicMock()
        intent = dict(instrument_id="a", signal_at="2026-11-26T20:00:00+00:00", session_close="2026-11-27T16:30:00+00:00", execution_session="2026-11-27")
        cutoff = datetime.fromisoformat("2026-11-27T18:00:00+00:00")
        for changes in (dict(execution_session="2026-11-26"), dict(signal_at="2026-11-27T09:00:00+00:00")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                load_fill(c, dict(intent, **changes), provider="test", fx_provider="test", as_of=cutoff)
        c.cursor.assert_not_called()

    def test_currency_mismatch_is_rejected_before_fx(self):
        c = MagicMock()
        cursor = c.cursor.return_value.__enter__.return_value
        cutoff = datetime.fromisoformat("2026-11-27T18:00:00+00:00")
        intent = dict(instrument_id="a", signal_at="2026-11-26T20:00:00+00:00",
                      session_close="2026-11-27T16:30:00+00:00", execution_session="2026-11-27")
        cursor.fetchmany.return_value = [(10, "USD", "valid", cutoff, cutoff, 1)]
        with self.assertRaisesRegex(ValueError, "currency mismatch"):
            load_fill(c, intent, provider="test", fx_provider="test", as_of=cutoff,
                      expected_currency="EUR")
        self.assertEqual(cursor.execute.call_count, 1)
