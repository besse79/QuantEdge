from hashlib import sha256
import unittest
import json
from quantedge.v2.listing_probe import examine, valid_isin


class Probe(unittest.TestCase):
    def setUp(self):
        self.row = dict(isin="BE0003470755",symbol="SOLB.BR",currency="EUR",mic="XBRU",issuer="SOLVAY")
        self.at = "2026-12-23T08:00:00Z"
        self.hit = dict(symbol="SOLB.BR",exchange="BRU",longname="Solvay SA",quoteType="EQUITY")
        self.meta = dict(symbol="SOLB.BR",currency="EUR",exchangeName="BRU",instrumentType="EQUITY",
                         exchangeTimezoneName="Europe/Brussels",longName="Solvay SA")

    def packet(self,path,obj):
        raw = json.dumps(obj).encode()
        return dict(self.row,url="https://query1.finance.yahoo.com/"+path,observed_at=self.at,
                    digest=sha256(raw).hexdigest(),execution_authorized=False),raw

    def run_probe(self, hits, n=253):
        search = self.packet("v1/finance/search?q=BE0003470755&quotesCount=10&newsCount=0",dict(quotes=hits))
        chart = self.packet("v8/finance/chart/SOLB.BR?range=2y&interval=1d&events=div%2Csplits",
                            dict(chart=dict(result=[dict(meta=self.meta,timestamp=list(range(n)))])))
        return examine(self.row,search,chart,self.at,self.at)

    def test_queue_only(self):
        d = self.run_probe([self.hit])
        self.assertEqual(d["state"],"REVIEW_IDENTITY")
        self.assertFalse(d["identity_approved"] or d["execution_authorized"])

    def test_unreliable(self):
        for hits in ([],[self.hit,self.hit],[dict(self.hit,exchange="AMS")],[dict(self.hit,longname="other")]):
            self.assertEqual(self.run_probe(hits)["state"],"INVESTIGATE")
        self.assertIn("SHORT_FEED",self.run_probe([self.hit],252)["blockers"])
        self.meta["currency"]="USD"
        self.assertIn("CHART_MISMATCH",self.run_probe([self.hit])["blockers"])

    def test_bad_isin_or_prelinked(self):
        self.assertFalse(valid_isin("BE0003470756"))
        self.row["mkd_candidate"]="x"
        with self.assertRaises(ValueError):
            self.run_probe([self.hit])
