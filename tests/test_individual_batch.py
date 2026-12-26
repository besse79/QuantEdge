import json
from hashlib import sha256
from unittest import TestCase
from unittest.mock import patch

import test_custody
from quantedge.v2.custody import request
from quantedge.v2.individual_batch import review


class Batch(TestCase):
    def setUp(self):
        c = test_custody.Custody()
        c.setUp()
        self.c = c
        meta = dict(chart=c.row["receipt"], received=c.row["seen"], session=c.row["as_of"])
        self.doc = dict(checked_at=c.at, errors={}, partial=[], execution_authorized=False,
                        receipts={"x": meta}, analysis=dict(rows=[c.row]))
        self.raw = json.dumps(self.doc).encode()
        self.digest = sha256(self.raw).hexdigest()
        self.key = request(c.row, self.digest)["key"]
        self.proof = sha256(b"exchange").hexdigest()
        c.grant["key"] = self.key
        c.grant["certificate"]["independent_sha256"] = self.proof
        self.packet = dict(bars=c.bars, events=[], documents={}, independent_document=b"exchange")

    def check(self, family="exchange"):
        op = dict(independent_sources={self.proof: (family, "fixture")})
        with patch("quantedge.v2.individual_batch.verified_lookup",
                   return_value={self.key: self.c.grant}.get):
            return review(self.raw, self.digest, self.c.at, operator=op,
                          manifest=(b"", b""), packets={self.key: self.packet})["rows"][0]

    def test_absence(self):
        result = review(self.raw, self.digest, self.c.at)
        self.assertEqual(result["rows"][0]["reasons"], ["NO_INDEPENDENT_RECEIPT"])

    def test_archive(self):
        with self.assertRaises(ValueError):
            review(self.raw+b" ", self.digest, self.c.at)
        with self.assertRaises(ValueError):
            review(self.raw, self.digest, "2025-01-01T00:00:00Z")

    def test_independence(self):
        self.assertTrue(self.check()["qualified"])
        self.assertFalse(self.check()["execution_authorized"])
        self.assertEqual(self.check("yahoo")["reasons"], ["NON_INDEPENDENT_SOURCE"])
        self.packet["independent_document"] = b"changed"
        self.assertEqual(self.check()["reasons"], ["UNAPPROVED_DOCUMENT"])

    def test_changed_bar(self):
        self.c.bars[-1]["close"] = 10
        self.assertFalse(self.check()["qualified"])
