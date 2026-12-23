import unittest
from quantedge.v2.net_reference import net_reference


class Compare(unittest.TestCase):
    def setUp(self):
        self.days=["2026-12-17","2026-12-18","2026-12-21"]
        self.prices={d:(100,100) for d in self.days}
        self.rates={d:(d,1) for d in self.days}

    def simulate(self,cc="EUR",lag=1):
        return net_reference(cc,self.days,self.prices,dict.fromkeys(self.days,1),self.rates,
                             fraction=False,tariff_name="zero",bps=0,lag=lag)

    def test_entitlement(self):
        self.assertAlmostEqual(self.simulate()["net"],0.01)
        self.assertEqual(self.simulate(lag=2)["net"],0)

    def test_no_whole_share(self):
        self.prices[self.days[1]]=(520,500)
        d=self.simulate()
        self.assertEqual(d["fees"],0)
        self.assertIsNone(d["net"])
        self.assertFalse(d["execution_authorized"] or d["traded"])

    def test_reject_calendar_and_rate(self):
        with self.assertRaises(ValueError):
            self.simulate("USD")
        self.days.pop(1)
        with self.assertRaises(ValueError):
            self.simulate()

    def test_missing_price(self):
        self.prices.pop(self.days[1])
        with self.assertRaises(ValueError):
            self.simulate()
