from unittest import TestCase
from quantedge.v2.filings import corroborate, describe, summary, excerpt, verify_partition

class Filings(TestCase):
    def setUp(self):
        self.body=("Issuer declared a quarterly dividend of $0.125 per share of common stock, "
                   "payable on March 18, 2026 to holders of record on March 1, 2026.")
        self.event=dict(event_id="A/10",instrument="A",symbol="A",currency="USD",
                        effective="2026-03-01",record="2026-03-01",payment="2026-03-18",
                        source_terms=["2026-03-01","0.125","2026-03-01","2026-03-18"],
                        available_at="2026-03-19T13:00:00Z",digest="f"*64,revision=1)
        self.member=dict(id="A",symbol="A",currency="USD",issuer_id="128")
        self.doc=dict(cik=128,sha256="b"*64,accession="1234567890-26-123456",
                      source="https://www.sec.gov/Archives/edgar/data/128/123456789026123456/a.htm",
                      observed_at="2026-03-19T12:00:00Z",
                      edgar_accepted_at="2026-02-20T12:00:00Z",offset=self.body.index("$"))
        self.cutoff="2026-03-20T00:00:00Z"

    def test_acceptance_never_implies_availability(self):
        d=corroborate(self.event,self.member,self.doc,self.doc,self.body,self.cutoff)
        self.assertTrue(d["accepted_before_ex"])
        self.assertFalse(d["observed_before_ex"])
        row=describe(self.event,[d])
        self.assertEqual(summary([row])["with_clause"],1)
        self.assertIsNone(row["published_at"])
        self.assertFalse(row["cash_credit_permitted"])
        self.assertFalse(row["execution_authorized"])

    def test_wrong_document(self):
        for change in (dict(cik=129),dict(source="https://example.org"),
                       dict(observed_at="2026-04-01T10:00:00Z")):
            d=dict(self.doc,**change)
            self.assertRaises(ValueError,corroborate,self.event,self.member,d,d,self.body,self.cutoff)
        self.assertRaises(ValueError,verify_partition,[self.event],dict(total=1,revision_sha256="b"*64))

    def test_ambiguity(self):
        for change in [("common","preferred"),("quarterly","special"),
                       ("$0.125","$0.1245"),("payable","unrelated"),
                       ("on March 18","on March 1"),("per share","and $4 per share")]:
            body=self.body.replace(*change)
            self.assertIsNone(excerpt(body,*self.event["source_terms"][1:],body.index("$")))

    def test_cents(self):
        body=self.body.replace("$0.125","12.5 cents")
        self.assertEqual(excerpt(body,*self.event["source_terms"][1:],self.doc["offset"]),self.doc["offset"])

    def test_two_sentences_need_explicit_link(self):
        text = ("The board of directors declared a quarterly dividend of $0.125 per common share. "
                "This dividend will be paid to stockholders of record on March 1, 2026, "
                "with a payment date of March 18, 2026.")
        def match(body):
            return excerpt(body, *self.event["source_terms"][1:], body.index("$"))
        self.assertEqual(match(text), text.index("$"))
        for old,new in (("This dividend", "Another dividend"), ("common", "preferred"),
                        ("declared", "proposed"), ("quarterly", "special"),
                        ("paid to", "paid subject to approval to"), ("record", "payment"),
                        ("payment date", "record date"), ("$0.125", "$0.1251"),
                        ("2026.", "2026, contingent on approval.")):
            with self.subTest(change=new):
                self.assertIsNone(match(text.replace(old,new)))

    def test_reversed_date_order_and_nonpayment(self):
        text = ("Board of directors authorized a cash dividend of $0.125 per share on its common stock. "
                "The dividend is payable on March 18, 2026 to shareholders of record on March 1, 2026.")
        for variant in (text.replace("payable", "not payable"), text.replace("March 18", "March 19"), text.replace("stock.", "stock. Extra sentence.")):
            self.assertIsNone(excerpt(variant,*self.event["source_terms"][1:],variant.index("$")))
        self.assertEqual(excerpt(text,*self.event["source_terms"][1:],text.index("$")),text.index("$"))
