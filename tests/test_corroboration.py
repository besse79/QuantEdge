import unittest
from quantedge.v2.corroboration import confirm


class Confirm(unittest.TestCase):
    def setUp(self):
        day = "2026-12-22"
        self.now = "2026-12-23T07:00:00Z"
        self.listing = dict(symbol="B", instrument_id="id", mic="XNYS", currency="USD",
                            session=day, valid_from=day+"T20:00:00Z", captured_at=day+"T23:15:00Z")
        self.roster = dict(session=day, decision=day+"T23:36:00Z", members=[self.listing],
                           original=["A"], added=["B"], removed=["A"], notice_receipt="abc",
                           membership_verified=False, paper_eligible=False, execution_authorized=False)
        self.notice = dict(approved=False, execution_authorized=False, holdings=["B"],
                           links=[dict(symbol="B", mic="XNYS", cik=5)],
                           changes=[["Dec 21, 2026","S&P 500",action,s,s,"Energy"]
                                    for action,s in [("Deletion","A"),("Addition","B")]])
        self.row = dict(symbol="B", mic="XNYS", currency="USD", mkd_candidate="id", cik="5",
                        date_added="2026-12-21",mkd_valid_from=self.listing["valid_from"],
                        wiki=True, dataset=True, spy_proxy=True)
        self.doc = dict(assembled_at=self.now, as_of="2026-12-23", markets=dict(SP500=[self.row]),
                        observed_only=True, membership_verified=False,spy_date="As of 21-Dec-2026",
                        provenance={k:dict(retrieved_utc=self.now) for k in
                                    ("sp_history","wiki","spy_holdings","sp_dataset","nasdaq","mkd")})

    def check(self):
        return confirm(self.roster,self.notice,self.doc,receipt="abc",decision=self.now,source="x")

    def test_forward_only(self):
        d = self.check()
        self.assertEqual(d["confirmations"],1)
        self.assertFalse(d["historical"] or d["membership_verified"] or d["execution_authorized"])

    def test_contested_or_changed(self):
        for change in (dict(wiki=False),dict(cik="6"),dict(mkd_candidate="other")):
            self.doc["markets"]["SP500"] = [dict(self.row,**change)]
            with self.assertRaises(ValueError):
                self.check()

    def test_not_backdated(self):
        self.now = self.roster["decision"]
        with self.assertRaises(ValueError):
            self.check()
