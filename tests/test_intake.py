import json
from hashlib import sha256
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from quantedge.v2.intake import inspect_chart, partition


class Intake(unittest.TestCase):
    def setUp(self):
        end = datetime(2026, 12, 22, 21, tzinfo=timezone.utc)
        self.sessions = [SimpleNamespace(day=t.date(), closes_at=t, cutoff=t+timedelta(hours=1))
                         for t in (end-timedelta(days=i) for i in reversed(range(253)))]
        self.meta = dict(symbol="X", exchangeName="NYQ", currency="USD",
                         exchangeTimezoneName="America/New_York",
                         firstTradeDate=self.sessions[0].closes_at.timestamp())
        self.member = dict(id="x", symbol="X", currency="USD", mic="XNYS", sector="Energy")
        self.at = (end+timedelta(hours=2)).isoformat()

    def packet(self, n, volume=10):
        q = dict(open=[10]*n, high=[11]*n, close=[10]*n, low=[9]*n, volume=[volume]*n)
        r = dict(meta=self.meta, timestamp=[s.closes_at.timestamp() for s in self.sessions[-n:]],
                 indicators=dict(quote=[q]))
        raw = json.dumps(dict(chart=dict(result=[r]))).encode()
        return raw, sha256(raw).hexdigest(), self.at

    def inspect(self, n, packet=None):
        raw, digest, seen = self.packet(n)
        return inspect_chart(raw, digest, self.member, seen, self.at, self.sessions, packet)

    def test_conflict_quarantined(self):
        r = self.inspect(253, self.packet(1, 25))
        self.assertEqual((r["daily_status"], r["present"]), ("QUOTE_CONFLICT", 252))

    def test_complete_is_not_approval(self):
        row = self.inspect(253, self.packet(1))
        self.assertEqual(row["present"], 253)
        self.assertNotIn("NO_PROVENANCE", row["data"])
        self.assertIn("EVENT_COVERAGE_UNPROVEN", row["data"])
        self.assertFalse(partition(["x"], [row])["execution_authorized"])

    def test_short_listing(self):
        self.meta["firstTradeDate"] = self.sessions[-58].closes_at.timestamp()
        row = self.inspect(58)
        self.assertEqual(row["warmup"], 195)
        self.assertIsNone(row["upper"])

    def test_wrong_venue(self):
        self.meta["exchangeName"] = "NMS"
        with self.assertRaises(ValueError):
            self.inspect(253)

    def test_inactive_observations_retained_for_review(self):
        raw,digest,seen=self.packet(253,volume=0)
        row=inspect_chart(raw,digest,self.member,seen,self.at,self.sessions)
        self.assertEqual(row["present"],253)
        self.assertEqual(len(row["zero_volume_days"]),253)
        self.assertIsNone(row["upper"])
