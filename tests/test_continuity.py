import unittest
from quantedge.v2.continuity import delta, window


class Continuity(unittest.TestCase):
    def setUp(self):
        url = "https://query1.finance.yahoo.com/v8/finance/chart/A?interval=1d&events=div,splits,capitalGains"
        self.a = dict(instrument_id="x", symbol="A", provider="yahoo", mic="XNYS", currency="USD",
                      url=url+"&period1=1&period2=10", observed_at="2026-01-02T00:00:00Z")
        self.b = dict(self.a, url=url+"&period1=4&period2=12", observed_at="2026-01-03T00:00:00Z")

    def events(self, *ts):
        return {("splits",str(x)):("2026-01-01",dict(date=x)) for x in ts}

    def test_inclusive_start_exclusive_end(self):
        d = delta(self.a,self.b,self.events(3,4,7),self.events(7,9,10))
        self.assertCountEqual([e["reason"] for e in d],
                              ["OUT_OF_WINDOW","DISAPPEARED","LATE_ADDITION","NEW_PERIOD"])

    def test_edited_terms(self):
        after = self.events(6)
        after["splits","6"][1]["amount"] = 1
        self.assertEqual(delta(self.a,self.b,self.events(6),after)[0]["reason"],"REVISION")

    def test_reject_wrong_identity(self):
        with self.assertRaises(ValueError):
            delta(self.a,dict(self.b, mic="XNAS"),{}, {})
        with self.assertRaises(ValueError):
            window(dict(self.a,url=self.a["url"]+"&period2=500"))
