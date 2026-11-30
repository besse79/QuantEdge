import unittest
from datetime import date, timedelta, datetime, timezone
from unittest.mock import MagicMock, patch
from quantedge.backtest import Bar
from quantedge.scanner import Candidate, scan

class ScannerTests(unittest.TestCase):
    @patch("quantedge.scanner.load_history")
    def test_ranking_deduplication_and_rejections(self, load):
        start=date(2025,1,1)
        end=start+timedelta(days=252)
        def history(mult):
            return tuple(Bar(start+timedelta(days=i),1+i*mult,1+i*mult) for i in range(253))
        load.side_effect=[history(1),history(2),ValueError("unqualified")]
        a,b,c=[Candidate(x,"test","EUR") for x in ("a","b","c")]
        result=scan(None,[a,a,b,c],start=start,end=end,as_of=datetime(2026,1,1,tzinfo=timezone.utc),
                    session_close=datetime.combine(end, datetime.min.time(), tzinfo=timezone.utc))
        self.assertEqual([x["instrument_id"] for x in result["ranked"]],["b","a"])
        self.assertEqual(result["unique_candidates"],3)
        self.assertEqual(result["rejected"][0]["instrument_id"],"c")
        self.assertFalse(result["paper_eligible"])
        self.assertTrue(all(row["signal_session"] == end.isoformat() and
                            row["signal_at"] == "2026-01-01T00:00:00+00:00"
                            for row in result["ranked"]))

    def test_preclose_bar_is_rejected_by_real_history_adapter(self):
        day = date(2025, 1, 2)
        close = datetime(2025, 1, 2, 17, tzinfo=timezone.utc)
        cutoff = datetime(2025, 1, 2, 19, tzinfo=timezone.utc)
        published = datetime(2025, 1, 2, 16, tzinfo=timezone.utc)
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [(day, 10, 11, "EUR", "valid", published, cutoff)]
        candidate = Candidate("00000000-0000-0000-0000-000000000001", "test", "EUR")
        report = scan(connection, [candidate], start=day, end=day, as_of=cutoff,
                      session_close=close)
        self.assertEqual(report["ranked"], [])
        self.assertIn("unqualified", report["rejected"][0]["reason"])

    @patch("quantedge.scanner.load_history")
    def test_invalid_close_rejected_before_history_read(self, load):
        day = date(2025, 1, 2)
        cutoff = datetime(2025, 1, 2, 18, tzinfo=timezone.utc)
        for close in (datetime(2025, 1, 2, 19, tzinfo=timezone.utc),
                      datetime(2025, 1, 2, 17),
                      datetime(2025, 1, 1, 17, tzinfo=timezone.utc)):
            with self.subTest(close=close), self.assertRaisesRegex(ValueError, "session close"):
                scan(None, [], start=day, end=day, as_of=cutoff, session_close=close)
        load.assert_not_called()
