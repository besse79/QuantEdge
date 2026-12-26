from datetime import date
import unittest
from quantedge.v2.quote_review import compare


class Quotes(unittest.TestCase):
    def setUp(self):
        self.days = ["2026-12-"+s for s in ("16","17","18","21","22")]
        self.bar = dict(open=11,high=12,low=9,close=10,volume=100)
        self.rows = {k:self.bar for k in self.days[:-1]}
        self.bad = dict(self.bar, low=10.5)
        self.html = "".join("<tr><td>"+date.fromisoformat(d).strftime("%A, %B %d, %Y")
                            +"</td><td>11</td><td>12</td><td>9</td><td>10</td><td>100</td></tr>"
                            for d in self.days)

    def test_strict_anchor_count_never_overrides(self):
        d = compare(self.rows,self.bad,self.html,self.days)
        self.assertEqual(d["anchors"],self.days[:-1])
        self.assertEqual(d["disagreement"],["low"])
        self.assertFalse(d["execution_authorized"] or d["substituted"])
        self.rows[self.days[0]]=dict(self.bar,volume=101)
        self.assertEqual(len(compare(self.rows,self.bad,self.html,self.days)["anchors"]),3)

    def test_bad_secondary(self):
        for body in ("",self.html*2,self.html.replace(">12<",">10<")):
            with self.assertRaises(ValueError):
                compare(self.rows,self.bad,body,self.days)

    def test_no_override_valid_bar(self):
        with self.assertRaises(ValueError):
            compare(self.rows,self.bar,self.html,self.days)


class Encoding(unittest.TestCase):
    def test_exact_image_and_unrelated_trade(self):
        from quantedge.v2.quote_review import explain_export
        a = dict(open=257.79998779296875, high=300, low=220, close=240, volume=16777216)
        b = dict(a, open="257.80", high="301", volume=16777217)
        r = explain_export(a, b)
        self.assertEqual(r["binary32_compatible"], ["open"])
        self.assertEqual(set(r["unexplained"]), {"high","volume"})
        self.assertEqual(set(r["flagged"]), {"open","high","volume"})
        self.assertFalse(r["qualified"] or r["execution_authorized"])
        self.assertEqual(b["open"], "257.80")

    def test_midpoint_neighbor_and_double(self):
        from quantedge.v2.quote_review import explain_export
        a = dict(open=512.0, high=520, low=510, close=511, volume=1)
        for value in ("512.000030517578125", "512.000031", "511.99998"):
            self.assertEqual(explain_export(a, dict(a, open=value))["unexplained"], ["open"])
        self.assertEqual(explain_export(dict(a,open=512.0000000001),
                                        dict(a,open="512.00002"))["unexplained"], ["open"])
