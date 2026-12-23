import unittest
from hashlib import sha256
import json
from quantedge.v2.product_type import classify


class Products(unittest.TestCase):
    def setUp(self):
        self.x=dict(symbol="DEEZW.PA",isin="FR0014004JF6",mic="XPAR",currency="EUR",issuer="DEEZER WARRANTS")
        self.at="2026-12-23T09:00:00Z"
        self.meta=dict(isin=self.x["isin"],mic="XPAR",product_data="FR0014004JF6-XPAR",
                       name=self.x["issuer"],symbol="DEEZW")

    def check(self,product,isin="FR0014004JF6",repeat=False):
        meta=json.dumps(dict(custom=dict(instrument=self.meta)))
        desc=f'<meta name="description" content="Stock Longer Name {product} {isin} XPAR Euronext Paris">'
        raw=((desc*2 if repeat else desc)+'<script data-drupal-selector="drupal-settings-json">'+meta+'</script>').encode()
        receipt=dict(self.x,digest=sha256(raw).hexdigest(),observed_at=self.at,execution_authorized=False,
                     url="https://live.euronext.com/en/product/equities/FR0014004JF6-XPAR")
        return classify(self.x,receipt,raw,self.at,self.at)

    def test_rights_distinct_from_issuer(self):
        row=self.check("Rights / Subscriptions")
        self.assertEqual(row["classification"],"EXCLUDE_RIGHTS")
        self.assertFalse(row["identity_approved"] or row["execution_authorized"])

    def test_unexpected_identity(self):
        with self.assertRaises(ValueError):
            self.check("Common Stock",isin="FR0000053944")
        with self.assertRaises(ValueError):
            self.check("Common Stock",repeat=True)
        self.meta["symbol"]="DEEZR"
        with self.assertRaises(ValueError):
            self.check("Common Stock")

    def test_unconfirmed_type(self):
        self.assertEqual(self.check("Preferred Stock")["classification"],"TYPE_REVIEW")
        with self.assertRaises(ValueError):
            self.check("unclassified")

    def test_long_form_certificate_labels_are_not_common_stock(self):
        for kind in ("Equity certificates","Real estate certificates","Others"):
            d=self.check(kind)
            self.assertEqual(d["classification"],"TYPE_REVIEW")
            self.assertEqual(d["product"],kind)
            self.assertFalse(d["execution_authorized"] or d["identity_approved"])
