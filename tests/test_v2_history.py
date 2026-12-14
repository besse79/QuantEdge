from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from quantedge.api import app
from quantedge.v2.history import classify, lineage


class IdentityTests(TestCase):
    def setUp(self):
        self.at = "2026-03-01T12:00:00Z"
        def evidence(i):
            return dict(observed_at=self.at, sha256=f"{i:064x}",
                        source=f"https://www.sec.gov/Archives/edgar/data/1/00000000012600000{i}/a.htm")
        self.record = dict(
            issuer=1, authorized=False, instrument=str(uuid4()), mic="XNYS",
            currency="USD", previous="OLD", current="NEW", transition="2026-02-01",
            issuer_publication_instant=None, available_at=self.at,
            other_instrument=dict(symbol="NEW", amount_usd="0.05", last_trading_day="2026-01-21",
                                  ex_to_pay={"2026-01-20": "2026-02-02"}),
            documents={name: evidence(i) for i, name in enumerate(
                ("bank_announcement", "supplement", "prospectus",
                 "blackrock_announcement", "blackrock_completion"))},
            sec_witnesses=[
                dict(evidence(i), accession=f"0000000001-26-00000{i}", ticker=ticker,
                     edgar_accepted_at=day+"T15:00:00Z", filing_day=day)
                for i, ticker, day in [(5,"OLD","2026-01-15"), (6,"NEW","2026-02-03")]
            ],
        )

    def test_receipt(self):
        self.assertFalse(lineage(self.record,self.at)["merge_permitted"])
        self.assertRaises(ValueError, lineage, self.record, "2026-02-15T00:00:00Z")
        for override in (dict(ticker="NEW"), dict(source="https://www.sec.gov/"),
                         dict(edgar_accepted_at="2026-04-02T00:00:00Z")):
            with patch.dict(self.record["sec_witnesses"][0], override):
                self.assertRaises(ValueError, lineage, self.record, self.at)
        bad = deepcopy(self.record)
        bad["sec_witnesses"].pop()
        self.assertRaises(ValueError, lineage, bad, self.at)

    def test_recycled_symbol(self):
        event=dict(instrument=self.record["instrument"], currency="USD", effective="2026-01-20",
                   ex="2026-01-20", symbol="NEW", amount="0.050")
        self.assertEqual(classify(self.record, event), "FOREIGN_IDENTITY")
        self.assertEqual(classify(self.record, dict(event, amount="0.04")), "IDENTITY_UNRESOLVED")
        self.assertEqual(classify(self.record, dict(event, symbol="OLD")), "SYMBOL_CONSISTENT")
        self.assertEqual(classify(self.record, dict(event, effective="2026-02-01", ex="2026-02-01")),
                         "SYMBOL_CONSISTENT")
        self.assertRaises(ValueError, classify, self.record, dict(event, currency="EUR"))

    def test_route(self):
        client = TestClient(app)
        path = "/v2/corporate-actions/"
        self.assertEqual(client.get(path + "BNY").status_code, 422)
        self.assertEqual(client.post(path + self.record["instrument"]).status_code, 405)
