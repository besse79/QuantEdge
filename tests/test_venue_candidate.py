from datetime import datetime, date
from hashlib import sha256
import unittest
import json
from quantedge.v2.venue_candidate import projection


class VenueCandidate(unittest.TestCase):
    def setUp(self):
        self.end = date(2026, 12, 22)
        self.at = "2026-12-23T07:00:00Z"
        self.identity = dict(mic="ARCX", instrument_id="x", currency="USD", symbol="SPY", provider="yahoo")
        meta = dict(symbol="SPY", currency="USD", exchangeName="PCX", exchangeTimezoneName="America/New_York")
        self.price = dict(open=11, high=13, low=9, close=12, volume=10)
        q = {k:[v] for k,v in self.price.items()}
        d = dict(meta=meta, timestamp=[1797949800], indicators=dict(quote=[q]))
        raw = json.dumps(dict(chart=dict(result=[d]))).encode()
        self.packet = raw, sha256(raw).hexdigest(), self.at

    def project(self, bars=(), market="XNYS"):
        return projection(self.identity, market, bars, self.packet, self.at, self.end, "policy")

    def test_isolated_and_market_specific(self):
        d = self.project()
        self.assertEqual(d["projected"]["observed"], 1)
        self.assertEqual(d["native"]["observed"], 0)
        self.assertFalse(d["approved"] or d["execution_authorized"])
        self.assertNotEqual(d["sha256"], self.project(market="XNAS")["sha256"])

    def test_no_replacement(self):
        bar = dict(self.price, day=self.end, currency="USD", ingested_at=datetime.fromisoformat(self.at),
                   quality_status="staged_unverified")
        self.assertEqual(self.project([bar])["daily"], "MATCH")
        bar["volume"] += 1
        d = self.project([bar])
        self.assertEqual(d["daily"], "CONFLICT")
        self.assertEqual(d["projected"], d["native"])

    def test_bad_pair_and_wrong_day(self):
        with self.assertRaises(ValueError):
            self.project(market="XLIS")
        self.end = date(2026, 12, 21)
        with self.assertRaises(ValueError):
            self.project()
