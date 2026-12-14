from decimal import Decimal as D
from unittest import TestCase
from quantedge.economics import decision, open_batch, tariff
from quantedge.v2.forward import RULES, choose, reconcile, validate


class Forward(TestCase):
    def setUp(self):
        self.fee = tariff("USD","stress")
        self.rule = RULES["weekly_net"]
        self.prices = {k:D(10) for k in "abcdefg"}
        self.rank = list(self.prices)
        self.scores = {k:.2-i*.001 for i,k in enumerate(self.rank)}

    def decide(self, held, due=True, banned=()):
        return decision(D(410), held, self.prices, self.rank, self.scores,
                        self.rule, self.fee, True, due, forbidden=banned)[1]

    def test_safety_beats_all_economic_rules(self):
        for due in (False,True):
            held = {"a":D("0.01")}
            target = self.decide(held,due,["a"])
            self.assertNotIn("a",target)
            _,_,fills,_ = open_batch("USD",self.fee,self.rule,True,D(410),held,
                                    target,self.prices,set(),D(410))
            self.assertEqual(fills[0],("a",D("-.01")))
        self.scores["a"]=-1
        self.assertNotIn("a", self.decide({"a":D(8)},False))

    def test_rank_and_both_costs(self):
        self.assertIn("g",self.decide({"g":D(8)}))
        self.scores["g"]=.01
        self.scores["f"]=.011
        self.scores.update(dict.fromkeys("abcde",.45))
        self.assertNotIn("g",self.decide({"g":D(8)}))
        self.assertIn("f",self.decide({"f":D(8)}))
        self.prices["e"]=D(1000)
        self.assertIn("g",decision(D(410),{"g":D(8)},self.prices,self.rank,
            self.scores,self.rule,self.fee,False,True)[1])

    def test_no_minimum_on_risk_reduction(self):
        held={"a":D(10)}
        _,_,orders,_=open_batch("EUR",self.fee,self.rule,True,D(400),held,
                                held.copy(),self.prices,set(),D(400))
        self.assertLess(orders[0][1],0)
        self.assertLess(-orders[0][1]*10,25)

    def test_quarter_isolation(self):
        bounds=["2024-01-02","2024-04-02","2024-07-02","2024-10-02","2025-01-02","2025-04-02"]
        empty=dict.fromkeys(("net","gross_same_fills","max_dd","trades","fixed","fx","slippage",
              "exposure","turnover","entries","closed_positions","partial_sales","additions",
              "open_net_eur","closed_net_eur","effective_positions","largest_close_weight",
              "EUR_weight","SPY","EXSA","rank5","avg_order","excess_equal","proportional",
              "proportional_bps"),0)
        empty.update(tariff="stress",execution_authorized=False,fraction=False,panel="prior")
        sample=[dict(empty,policy=p,start=a,end=b) for a,b in zip(bounds,bounds[1:]) for p in RULES]
        first=choose(sample,bounds[4])
        sample[-1]["net"]=5
        self.assertEqual(choose(sample,bounds[4]),first)
        self.assertRaises(ValueError,reconcile,sample[-1])
        self.assertRaises(ValueError,choose,sample[1:],bounds[4])
        sample[-1]["net"]=0
        paths=[dict(empty,policy=p,start=bounds[4],end=bounds[5],tariff=t,proportional_bps=b)
               for p in (*RULES,"walk_forward") for t,b in [("stress",0),("stress",10),("adverse",25)]]
        doc=dict(certified=False,execution_authorized=False,panel="prior",fractional=False,
                 quarters=sample,rules={bounds[4]:first},continuous=paths)
        validate(doc)
        doc["rules"][bounds[4]]="bad"
        self.assertRaises(ValueError,validate,doc)
        self.assertRaises(ValueError,reconcile,dict(empty,fixed=.5))
