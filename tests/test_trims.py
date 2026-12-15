import unittest
from decimal import Decimal as D
from quantedge.economics import open_batch, tariff, Policy
from quantedge.v2.trims import compare


class Trims(unittest.TestCase):
    def trade(self, units, target, buffer=D('.02'), price=D(1), frac=True):
        held = {'A': D(units)}
        goal = {'A': D(target)} if target else {}
        cash = D(500) - held['A']*price
        balance, _, fills, _ = open_batch('EUR', tariff('EUR','stress'),
            Policy("test", minimum=D(25)), frac, cash, held, goal, {'A':price},
            {}, cash, trim_buffer=buffer)
        self.assertEqual(len(fills), 1 if units != held.get('A', 0) else 0)
        self.assertLessEqual(held.get('A',0)*price,(balance+held.get('A',0)*price)*D('.20'))
        return held.get('A',0)

    def test_only_on_breach(self):
        self.assertEqual(self.trade(99,99),99)
        self.assertEqual(self.trade(100,100), D('89.819999'))
        self.assertEqual(self.trade(100,100,D(0)), D('99.799999'))

    def test_exit_and_smaller_targets_win(self):
        self.assertEqual(self.trade(101,0),0)
        self.assertEqual(self.trade(101,60),60)
        self.assertEqual(self.trade(1,1,price=D(105),frac=False),0)

    def test_no_custom_caps(self):
        for v in (None, D('-.02'), D('.20'), 0.02):
            with self.assertRaises(ValueError):
                self.trade(100,100,v)

    def test_missing_stress(self):
        with self.assertRaises(ValueError):
            compare({'paths':[]},[])
