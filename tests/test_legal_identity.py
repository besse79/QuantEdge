from hashlib import sha256
import unittest
import json
from quantedge.v2.legal_identity import check_lead


class LegalIdentity(unittest.TestCase):
    def setUp(self):
        self.now="2026-12-23T09:00:00Z"
        self.row=dict(isin="BE0003696102",issuer="ACCENTIS",provider_name="Accentis N.V.",
                      identity_approved=False,execution_authorized=False)
        self.reg=dict(status="ISSUED",initialRegistrationDate="2016-01-01T00:00:00Z",
                      lastUpdateDate="2026-12-01T00:00:00Z",nextRenewalDate="2027-01-01T00:00:00Z")
        code="54930007UGXYFVEVLI55"
        body=dict(lei=code,registration=self.reg, entity=dict(status="ACTIVE",legalName=dict(name="ACCENTIS")))
        self.data=dict(meta=dict(goldenCopy=dict(publishDate=self.now),pagination=dict(total=1)),
                       data=[dict(id=code,attributes=body)])

    def verify(self):
        raw=json.dumps(self.data).encode()
        receipt=dict(url="https://api.gleif.org/api/v1/lei-records?filter%5Bisin%5D=BE0003696102",
                     digest=sha256(raw).hexdigest(),observed_at=self.now,execution_authorized=False,
                     isin=self.row["isin"])
        return check_lead(self.row,(receipt,raw),self.now,self.now)

    def test_exact_name_only(self):
        result=self.verify()
        self.assertEqual(result["status"],"EXCHANGE_ONLY")
        self.assertFalse(result["identity_approved"] or result["execution_authorized"])

    def test_no_current_status(self):
        self.reg["nextRenewalDate"]=self.now
        self.assertEqual(self.verify()["status"],"ENTITY_REVIEW")
        self.data["meta"]["pagination"]["total"]=2
        self.assertEqual(self.verify()["status"],"NOT_UNIQUE")

    def test_identifier_swap(self):
        self.data["data"][0]["id"]="54930007UGXYFVEVLI56"
        with self.assertRaises(ValueError):
            self.verify()
