import unittest
from quantedge.v2.custody import request, assess_window, fingerprint
from quantedge.calendar import exchange_sessions
from quantedge.v2.registry import coverage
from datetime import date


class Custody(unittest.TestCase):
    def setUp(self):
        day = date(2026, 12, 21)
        self.at = '2026-12-22T08:30:00Z'
        dates = [str(x.day) for x in exchange_sessions("XNYS", date(2025, 6, 1), day)][-253:]
        member = dict(id="x", symbol="AAA", mic="XNYS", currency="USD")
        seen = '2026-12-22T02:00:00Z'
        self.bars = [dict(member, day=d, open=10, low=9, high=12, close=11, volume=10,
                          provider="yahoo", digest="a"*64, seen=seen) for d in dates]
        self.row = dict(member, zero_volume_days=[], bars_sha256=fingerprint(self.bars), receipt="a"*64, seen=seen, start=dates[0], as_of=dates[-1],
                        daily_digest=None, daily_seen=None, daily_status="NO_DAILY_RECEIPT",
                        upper=None, data=[], present=253, warmup=0, event_candidates={},
                        missing_after_listing=[], execution_authorized=False)
        self.item = request(self.row, "b"*64)
        digest = coverage([], "x", dates[0], dates[-1], self.at)["manifest_sha256"]
        cert = dict(instrument="x", start=dates[0], end=dates[-1], observed_at=seen,
                    available_at=seen, zone="America/New_York", source="fixture",
                    identity_verified=True, verified=True, basis_verified=True,
                    mic="XNYS", currency="USD", manifest_sha256=digest, basis="raw",
                    bar_sources=["a"*64])
        self.grant = dict(certificate=cert, producer="p", reviewer="r", revoked=False,
                          approved=True, key=self.item["key"], bars_sha256=fingerprint(self.bars),
                          approved_at=seen, expires_at="2026-12-23T00:00:00Z")

    def check(self, grant):
        return assess_window(self.item, self.bars, [], {}, self.at, lookup=lambda _: grant)

    def test_isolated_positive_and_no_grant(self):
        self.assertFalse(self.check(None)["qualified"])
        result = self.check(self.grant)
        self.assertTrue(result["qualified"])
        self.assertFalse(result["execution_authorized"])

    def test_mismatch_and_self_approval(self):
        for change in (dict(reviewer=" P "), dict(revoked=True), dict(key="bad"),
                       dict(expires_at=self.at), dict(bars_sha256="changed")):
            with self.assertRaises(ValueError):
                self.check(dict(self.grant, **change))

    def test_short_listing_never_admitted(self):
        self.item = request(dict(self.row, warmup=1, present=252), "b"*64)
        with self.assertRaises(ValueError):
            self.check(self.grant)

    def test_data_change_and_premature_review(self):
        self.item["evidence"]["data"].append("MISSING_OR_DUPLICATE")
        with self.assertRaises(ValueError):
            assess_window(self.item,self.bars,[],{},self.at,lookup=lambda _: self.grant)

    def test_external_review_cannot_replace_observations(self):
        self.bars[5]["close"] = 10
        with self.assertRaises(ValueError):
            self.check(dict(self.grant, bars_sha256=fingerprint(self.bars)))

    def test_inactive_session_blocks_even_if_unreported(self):
        self.bars[5]["volume"]=0
        self.row["bars_sha256"]=fingerprint(self.bars)
        self.item=request(self.row,"b"*64)
        with self.assertRaises(ValueError):
            self.check(dict(self.grant,key=self.item["key"],bars_sha256=self.row["bars_sha256"]))
        self.item=request(dict(self.row,zero_volume_days=[self.bars[5]["day"]]),"b"*64)
        self.assertEqual(self.item["state"],"REVIEW_ACTIVITY")
        with self.assertRaises(ValueError):
            self.check(None)
