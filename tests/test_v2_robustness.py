from datetime import date, timedelta
from unittest import TestCase
from unittest.mock import patch
from fastapi.testclient import TestClient

from quantedge.api import app
from quantedge.v2.robustness import RULES, PANEL, QUARTERS, FIELDS, summarize


class CostReview(TestCase):
    def setUp(self):
        periods = {q:(i,i+1) for i,q in enumerate(QUARTERS)}
        periods.update(dev=(0,2), validation=(2,4), test12=(4,8), **{"24m":(0,8)})
        def day(i):
            return str(date(2022,1,1) + timedelta(days=91*i))
        names = {p:{c:[c+i for i in ids] for c in ("EUR","USD")}
                 for p,ids in zip(PANEL,("1","2","12"))}
        rows = [dict(dict.fromkeys(FIELDS,0), stage=stage, start=day(a), end=day(b),
                     policy=policy, panel=panel, fraction=flag, execution_authorized=False,
                     tariff="stress", proportional_bps=0)
                for stage,(a,b) in periods.items() for policy in RULES
                for panel in PANEL for flag in (True,False)]
        self.doc = dict(checked_at="2025-01-01T12:00:00Z", universe=names, paths=rows,
                        initial_cash=500, execution_authorized=False, certified=False)

    def test_strata(self):
        result = summarize(self.doc, "weekly_band", True)
        self.assertEqual(result["paths"], 792)
        self.assertFalse(result["certified"])
        with patch.dict(self.doc["universe"]["prior"], EUR=["EUR2"]):
            self.assertRaises(ValueError, summarize, self.doc, "daily", False)
        self.doc["paths"].pop()
        self.assertRaises(ValueError, summarize, self.doc, "daily", False)

    def test_changed_economics(self):
        for alteration in (dict(fixed=1), dict(open_net_eur=1), dict(execution_authorized=True),
                           dict(net=0.1), dict(trades=2), dict(end="2022-01-05"),
                           dict(under_5=1), dict(start="2022-02-01"), dict(SPY=0.4)):
            with patch.dict(self.doc["paths"][0], alteration):
                self.assertRaises(ValueError, summarize, self.doc, "daily", True)

    def test_no_client_paths(self):
        client = TestClient(app)
        self.assertEqual(client.get("/v2/economics?policy=../file").status_code,422)
        self.assertEqual(client.post("/v2/economics").status_code,405)
