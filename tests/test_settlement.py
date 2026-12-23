from hashlib import sha256
import unittest
from quantedge.v2.custody import fingerprint
from quantedge.v2.settlement import claim,review


class Settlement(unittest.TestCase):
    def setUp(self):
        self.row=dict(symbol="X",mic="XAMS",day="2026-01-05",adjustment_authorized=False,
                      paper_eligible=False,payment_fx_verified=False,
                      terms=dict(instrument_id="x",currency="USD",amount="2",source="https://issuer.invalid",
                                 kind="capital_repayment",old_shares="20",new_shares="19"))
        self.key=claim(self.row)
        self.at="2026-02-01T10:00:00Z"
        self.digest=sha256(b"fixture").hexdigest()
        self.doc=dict(key=self.key,type="custodian_settlement",basis="per_old_share",source_currency="USD",
                      settled_currency="EUR",kind="capital_repayment",instrument_id="x",ex_day="2026-01-05",
                      disputed=False,statement_sha256=self.digest,line_id="one",credited_at=self.at,
                      fixed_at="2026-01-25T10:00:00Z",received_at=self.at,payment_day="2026-01-31",
                      usd_per_old_share="2",eur_per_old_share="1.8",contract_eur_per_usd="0.9")

    def check(self,**changes):
        doc=dict(self.doc,**changes)
        g=dict(key=self.key,approved=True,revoked=False,approved_at=self.at,
               expires_at="2026-03-01T10:00:00Z",settlement_sha256=fingerprint(doc))
        return review([self.row],self.at,lookup=lambda key:g,receipts={self.key:doc},
                      statements={self.digest:b"fixture"})

    def test_isolated_review(self):
        d=self.check()
        self.assertTrue(d["records"][0]["payment_fx_verified"])
        self.assertFalse(d["records"][0]["adjustment_authorized"] or d["execution_authorized"])

    def test_reject_reference_or_inexact_conversion(self):
        for change in (dict(type="ecb"),dict(type="issuer_election"),dict(kind="dividend"),
                       dict(payment_day="2026-02-02"),dict(contract_eur_per_usd="0.899999"),
                       dict(received_at="2026-02-04T10:00:00Z"),dict(disputed=True),dict(basis="new")):
            with self.assertRaises(ValueError):
                self.check(**change)

    def test_missing_and_duplicate(self):
        d=review([self.row],self.at,lookup=lambda _:None,receipts={},statements={})
        self.assertFalse(d["records"][0]["payment_fx_verified"])
        with self.assertRaises(ValueError):
            review([self.row]*2,self.at,lookup=lambda _:None,receipts={},statements={})
