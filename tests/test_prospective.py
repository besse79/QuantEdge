from datetime import datetime, timezone
import json
import unittest
from quantedge.v2.prospective import inspect


class Tests(unittest.TestCase):
    def test_receipt(self):
        t = datetime.fromtimestamp(1800000000, timezone.utc)
        r = dict(symbol="XX", mic="XNYS", cik="1", currency="USD", issuer="Test")
        c = dict(r, name="Test Inc.")
        m = dict(symbol="XX", exchangeName="NYQ", currency="USD", instrumentType="EQUITY",
                 longName="Test Inc", regularMarketTime=1799999999)

        def run(meta=m, close=1, sec=c, row=r):
            d = dict(meta=meta, timestamp=[1799999000],
                     indicators=dict(quote=[dict(close=[close])]))
            raw = json.dumps(dict(chart=dict(error=None, result=[d]))).encode()
            return inspect(row, raw, t, t.date(), t, corroborated=sec)

        for close in (None, False, -1, 0, "0", float("nan"), 1):
            result = run(close=close)
            self.assertEqual(result["reason"], "CORROBORATED")
            self.assertEqual(result["close_observed"], close == 1)
            self.assertFalse(result["execution_authorized"] or result["historical"] or result["approved"])
        for k in m:
            self.assertNotEqual(run({**m, k: "X"})["reason"], "CORROBORATED")
        self.assertEqual(run(sec=None)["reason"], "SEC_DIRECTORY")
        self.assertEqual(run(sec=dict(c, cik="2"))["reason"], "SEC_DIRECTORY")
        self.assertEqual(run(dict(m, regularMarketTime=1800000001))["reason"], "SESSION")
        eu = dict(r, mic="XPAR", currency="EUR", isin="FR0011040500")
        meta = dict(m, currency="EUR", exchangeName="PAR", longName="Test")
        self.assertEqual(run(meta, row=eu)["reason"], "CORROBORATED")
        self.assertEqual(run(meta, row=dict(eu, isin="FR0011040501"))["reason"], "ISIN")
        self.assertEqual(run(dict(meta, longName="Test S.A."), row=eu)["reason"], "LEGAL_SUFFIX_REVIEW")
        self.assertEqual(run(meta, row=dict(eu, isin=""))["reason"], "ISIN")
        self.assertEqual(inspect(r, b'{"a":1,"a":2}', t, t.date(), t)["reason"], "MALFORMED")
