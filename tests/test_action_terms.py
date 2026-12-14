from unittest import TestCase
from quantedge.v2.terms import transformation, ratio

class TermsTests(TestCase):
    def setUp(self):
        self.v = dict(kind="split", complex=False, factor="4:1", documentary_ratio="4:1",
                      terms_day="2026-03-01", state="announced", legs=None,
                      status=dict(pre="PROVIDER_FACTOR", post="SAME_SCALE"),
                      adjacent_scale_corroborated=True, adjustment_permitted=False,
                      share_terms_permitted=False)

    def test_exact_direction(self):
        self.assertEqual(ratio("0.125:1"),ratio("1:8"))
        for bad in ["0:0", "1:0", "-1:2", "inf:1", "2e9:2", "1:1:1"]:
            self.assertRaises(ValueError,ratio,bad)
        self.assertFalse(transformation(self.v)["post_shares"])
        for bad in [dict(kind="reverse_split"), dict(factor="4:3"),
                    dict(share_terms_permitted=True),dict(adjustment_permitted=True),
                    dict(status=dict(pre="ABSENT",post="SAME_SCALE"))]:
            self.assertRaises(ValueError,transformation,{**self.v, **bad})

    def test_successive_factors_and_merger(self):
        self.v["status"]["post"] = "PROVIDER_FACTOR"
        self.v.update(complex=True,kind="spinoff_merger",factor="1272:1000",
                      documentary_ratio="0.135343148384084:1", legs=[
                      dict(operation="spinoff",ratio="1:1",target="SpinCo"),
                      dict(operation="merger",ratio="0.135343148384084:1",source="SpinCo",target="Waters")])
        result=transformation(self.v)
        self.assertNotEqual(result["terms_ratio"],result["provider_price_factor"])
        self.assertEqual(len(result["legs"]),2)
        self.assertFalse(result["apply_price_factor"])
        self.v["legs"][1]["source"]="other"
        self.assertRaises(ValueError,transformation,self.v)
        self.v["legs"].pop()
        self.assertRaises(ValueError,transformation,self.v)

    def test_reverse_after_detachment(self):
        self.v.update(complex=True,kind="spinoff_reverse",factor="1907:2000",
                      documentary_ratio="1:2", legs=[
                      dict(operation="spinoff",ratio="1:2",target="Aerospace",time_et="00:01"),
                      dict(operation="reverse_split",ratio="1:2",source="HON",time_et="00:02")])
        self.assertEqual(transformation(self.v)["legs"][1]["source"],"HON")
        self.v["legs"][1]["time_et"]="00:00"
        self.assertRaises(ValueError,transformation,self.v)

    def test_incomplete_scale_is_visible(self):
        self.v.update(adjacent_scale_corroborated=False,status=dict(pre="ABSENT",post="UNRESOLVED"))
        self.assertFalse(transformation(self.v)["adjacent_scale_corroborated"])
