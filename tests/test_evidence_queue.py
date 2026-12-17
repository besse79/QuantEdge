from unittest import TestCase
from quantedge.v2.evidence_queue import compare, read, roster, stamp


class Queue(TestCase):
    def test_conflict_overrides_match(self):
        item = dict(ex="2026-01-02", amount="1.20", record="r", payment="p", accession="a")
        event = dict(kind="dividends", effective_date=item["ex"], values=dict(amount=1.2))
        self.assertEqual(compare(event, []), "SINGLE_SOURCE")
        self.assertEqual(compare(event, [item]), "SEC_AND_CALENDAR")
        for patch in (dict(amount="2"), dict(ex="other"), dict(payment="other")):
            self.assertEqual(compare(event, [item, item | patch]), "CONFLICT")
        self.assertEqual(compare(dict(kind="split"), []), "TRANSFORMATION_REVIEW")

    def test_snapshot(self):
        t = "2026-01-01T10:00:00+00:00"
        x = dict(mkd_candidate="00000000-0000-0000-0000-000000000001",
                 symbol="AAA", currency="USD", mic="XNAS", cik="1", mkd_valid_from=t)
        snap = dict(membership_verified=False, observed_only=True, assembled_at=t,
                    markets=dict(SP500=[x], EURONEXT=[]))
        self.assertEqual(len(roster(snap, stamp(t))[0]), 1)
        with self.assertRaises(ValueError):
            roster(snap, stamp(t.replace("10:", "09:")))
        snap["markets"]["SP500"].append(x)
        with self.assertRaises(ValueError):
            roster(snap, stamp(t))
        with self.assertRaises(ValueError):
            read('{"x":1,"x":2}')
