from hashlib import sha256
import unittest
import json
from quantedge.v2.listing_probe import examine, valid_isin


class Probe(unittest.TestCase):
    def setUp(self):
        self.row = dict(isin="BE0003470755",symbol="SOLB.BR",currency="EUR",mic="XBRU",issuer="Solvay SA")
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

    def test_legal_suffix_needs_review(self):
        self.row["issuer"]="Solvay"
        self.assertIn("LEGAL_SUFFIX_REVIEW",self.run_probe([self.hit])["blockers"])

    def test_isolated_window(self):
        from datetime import date
        from quantedge.calendar import exchange_sessions
        from quantedge.v2.listing_probe import stage
        sessions=exchange_sessions("XBRU",date(2025,9,1),date(2026,12,22))
        stamps=[int(x.closes_at.timestamp()) for x in sessions[-253:]]
        quote={k:[v]*253 for k,v in dict(open=10,close=11,low=9,high=12,volume=100).items()}
        entry=dict(meta=dict(self.meta,firstTradeDate=stamps[0]), timestamp=stamps,
                   indicators=dict(quote=[quote]))
        packet=self.packet("v8/finance/chart/SOLB.BR?range=2y&interval=1d&events=div%2Csplits",
                           dict(chart=dict(result=[entry])))
        search=self.packet("v1/finance/search?q=BE0003470755&quotesCount=10&newsCount=0",
                           dict(quotes=[self.hit]))
        d=stage(self.row,search,packet,None,self.at,self.at,sessions)
        self.assertIn("IDENTITY",d["window"]["blockers"])
        self.assertEqual(d["window"]["present"],253)
        self.assertNotIn("score",d["window"])
        self.assertFalse(d["execution_authorized"])
        with self.assertRaises(ValueError):
            stage(self.row,search,packet,(dict(packet[0],isin="X"),b""),self.at,self.at,sessions)
